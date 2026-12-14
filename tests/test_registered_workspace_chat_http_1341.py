"""Actual registered workspace HTTP acceptance; native I/O is offline."""

import asyncio
import hashlib
import hmac
import json
import os
import unittest
from dataclasses import asdict, replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
import httpx2
from fastapi import Depends, FastAPI
from test_registered_gemini_paper_http_1341 import make_gemini_fixture

from sigma import (
    api,
    chat,
    chat_supervisor,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    lean_explorer,
    login_sessions,
    workspace_inference_ingress,
)
from sigma.cloud_auth import current_principal as real_current_principal
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.inference_vertex import dispatch_vertex
from sigma.provider_admission import ProviderLimitError
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_release_policy import (
    OrdinaryExecutionBudgetPolicy,
    SignedVertexObservation,
    VerifiedVertexGrantSource,
    VertexGrantObservation,
)
from sigma.provider_workspace_operations import (
    WorkspaceOperation,
    _same_operation,
    workspace_scope_key,
)


class RegisteredWorkspaceChatHTTP(unittest.IsolatedAsyncioTestCase):
    def test_legacy_intent_requires_the_original_full_digest(self):
        legacy = WorkspaceOperation("workspace", "chat_turn", str(uuid4()), str(uuid4()), "a" * 64)
        marker = asdict(legacy)
        del marker["semantic_v2_sha256"]
        versioned = replace(legacy, semantic_v2_sha256="b" * 64)
        self.assertTrue(_same_operation(marker, versioned))
        self.assertFalse(_same_operation(marker, replace(versioned, input_sha256="c" * 64)))

    def test_lean_intent_keeps_packet_and_objective_when_switching_provider(self):
        browser = BrowserAuthority("fixture-owner", "fixture-generation", "fixture-proof")
        operation_id = str(uuid4())
        request = {
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
            "expected_binding": "sponsored",
            "objective": "Explain the proof",
        }

        def intent(body, packet="fixture-packet-digest"):
            return workspace_inference_ingress.operation_intent(
                browser,
                kind="lean_analysis",
                operation_id=operation_id,
                resource_id="fixture-dossier",
                semantic_input={"request": body, "packet_sha256": packet},
            )

        with patch.object(
            workspace_inference_ingress,
            "verified_workspace",
            return_value=SimpleNamespace(workspace_id="workspace"),
        ):
            original = intent(request)
            switched = intent(
                {
                    **request,
                    "model": "gemini-3.7-flash",
                    "reasoning_effort": "low",
                    "expected_binding": None,
                }
            )
            self.assertNotEqual(original.input_sha256, switched.input_sha256)
            self.assertEqual(original.semantic_v2_sha256, switched.semantic_v2_sha256)
            self.assertNotEqual(
                original.semantic_v2_sha256, intent(request, "other-packet").semantic_v2_sha256
            )
            self.assertNotEqual(
                original.semantic_v2_sha256,
                intent({**request, "objective": "Different objective"}).semantic_v2_sha256,
            )

    def test_minimal_thinking_can_reach_provider_specific_validation(self):
        common = {
            "model": "gemini-3.5-flash",
            "reasoning_effort": "minimal",
            "operation_id": str(uuid4()),
            "expected_binding": "fixture",
        }
        conversation = str(uuid4())
        messages = [
            {"speaker": "human", "text": "Question"},
            {"speaker": "ai_1", "text": "Answer"},
        ]
        for cls, extra in (
            (
                api.ChatTurnRequest,
                {"conversation_id": conversation, "speaker": "ai_2", "messages": messages},
            ),
            (
                api.ChatSupervisorRequest,
                {
                    "conversation_id": conversation,
                    "messages": messages,
                    "research_objective": "Question",
                },
            ),
            (api.LeanAnalysisRequest, {"declaration": "Nat.add_comm"}),
        ):
            with self.subTest(schema=cls.__name__):
                parsed = cls.model_validate({**common, **extra})
                self.assertEqual(parsed.reasoning_effort, "minimal")
                # Syntax does not grant a model/effort pair. The authenticated
                # selected catalog is still checked at the actual ingress.
                with self.assertRaises(ValueError):
                    cls.model_validate({**common, **extra, "reasoning_effort": "invalid"})

    async def test_native_workspace_turn_supervisor_and_lean_replay(self):
        await self._exercise_workspace(ordinary=False)

    async def test_ordinary_workspace_bounded_first_call(self):
        await self._exercise_workspace(ordinary=True)

    async def _exercise_workspace(self, *, ordinary: bool):
        fixture = make_gemini_fixture()
        fixture.bounded_first_call = ordinary
        if ordinary:
            # Reproduce the successful local 3.7 Flash response whose omitted
            # cache count previously prevented workspace publication.
            fixture.selected_model = "gemini-3.7-flash"
        try:
            await fixture.asyncSetUp()
            workspace = cloud_workspaces.current()
            assert workspace is not None
            vertex = fixture.connection
            sponsor = opaque_connection_id(
                fixture.owner,
                "chatgpt_sponsored",
                f"cloud_service_api_key:{workspace.subject_hash}",
            )
            scope = workspace_scope_key(workspace.workspace_id)
            key = b"fixture-only-workspace-verifier-key-00000000"
            grant = VertexGrantObservation(
                fixture.owner,
                scope,
                vertex,
                fixture.access.account_subject,
                fixture.access.project_id,
                fixture.access.location,
                fixture.access.credential_generation,
                fixture.selected_model,
                "high",
                fixture.observation_time,
                fixture.observation_time + 300,
                "workspace-fixture-grant",
                "successful_generation",
            )

            def source_for(observation):
                signature = hmac.new(key, observation.canonical(), hashlib.sha256).hexdigest()
                return VerifiedVertexGrantSource(
                    verifier_key=key,
                    observations=(SignedVertexObservation(observation, signature),),
                )

            source = source_for(grant)
            project_source = source_for(replace(grant, project=fixture.view.project.id))
            registration = (
                fixture.registration
                if ordinary
                else ProviderRegistration(
                    fixture.root, vertex_source=source, vertex_scope_verifier=source.verifies_scope
                )
            )
            ordinary_policy = OrdinaryExecutionBudgetPolicy(registration)
            with cloud_research._transaction() as db:
                db.execute("DELETE FROM jobs WHERE session_id=?", (fixture.run_id,))
            budget = ExecutionBudget(
                1,
                2_000_000,
                Decimal("10.0000000001"),
                "all_provider",
                Limits(30, 500000, 1000000, 4000),
            )
            foreign_subject = "foreign-workspace-chat-subject"
            foreign_email = "foreign-workspace-chat@example.invalid"
            foreign_raw = uuid4().hex
            foreign_root = workspace.path / "foreign-chat"
            foreign_root.mkdir(mode=0o700)
            foreign_workspace = cloud_workspaces.Workspace(
                "foreign-chat-workspace",
                "foreign-chat-hash",
                foreign_root,
                foreign_email,
                foreign_subject,
            )
            cfg = cloud_auth.config()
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
            principal = cloud_auth.resolve_session(foreign_raw)
            assert principal is not None
            self.assertEqual(principal.subject, foreign_subject)
            application = FastAPI()
            application.exception_handlers.update(api.app.exception_handlers)
            application.router.routes.extend(api.app.router.routes)
            application.include_router(
                registration.router(), dependencies=[Depends(api.cloud_workspace_scope)]
            )
            application.middleware("http")(cloud_auth.middleware)
            application.state.provider_registration = registration
            application.state.provider_registration_enabled = True
            calls = []
            policies = []
            budgets = {}

            async def policy(browser, operation):
                self.assertEqual(browser, fixture.browser)
                self.assertEqual(operation.workspace_id, workspace.workspace_id)
                self.assertEqual(operation.scope_key, scope)
                self.assertEqual(len(operation.input_sha256), 64)
                policies.append((operation.kind, operation.operation_id))
                result = await ordinary_policy.workspace(browser, operation) if ordinary else budget
                budgets[operation.operation_id] = result
                return result

            application.state.registered_workspace_budget_policy = policy
            assessment = {
                "rubric": dict(chat_supervisor.RUBRIC),
                "assessment": "The participants have articulated distinct approaches.",
                "action": "continue",
                "recipient": None,
                "guidance": "",
                "breakthrough_candidate": False,
                "breakthrough_invalidated": False,
            }

            async def adapter(prepared, **kwargs):
                binding = prepared.admission.binding

                async def handler(request):
                    self.assertEqual(binding.owner, fixture.owner)
                    self.assertEqual(binding.connection_id, sponsor)
                    self.assertEqual(binding.funding, "sponsored")
                    self.assertEqual(binding.project, scope)
                    self.assertEqual(
                        request.headers["Authorization"], "Bearer fixture-provider-key-123456789"
                    )
                    wire = hashlib.sha256(request.content).hexdigest()
                    native = json.loads(request.content)
                    self.assertNotIn("previous_response_id", native)
                    self.assertIn("Workspace fixture question", str(native["input"]))
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT state,wire_sha,funding,workspace_id,operation_id "
                            "FROM provider_attempts_v1 WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        self.assertEqual(
                            tuple(row),
                            (
                                "intent",
                                wire,
                                "sponsored",
                                workspace.workspace_id,
                                binding.operation_id,
                            ),
                        )
                    calls.append((binding.attempt_id, binding.operation_id, wire))
                    answer = (
                        json.dumps(assessment)
                        if "METACOGNITIVE SUPERVISOR" in native["instructions"]
                        else "Workspace fixture reply"
                    )
                    return httpx.Response(
                        200,
                        json={
                            "status": "completed",
                            "model": binding.model,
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

                kwargs["transport"] = httpx.MockTransport(handler)
                return await dispatch_openai(prepared, **kwargs)

            stale_once = False
            original_respond = chat.respond_workspace

            async def race_selection(*args, **kwargs):
                nonlocal stale_once
                if stale_once:
                    stale_once = False
                    saved = registration.store.initialize(fixture.owner)
                    result = registration.store.mutate(
                        fixture.owner,
                        fixture.browser.generation,
                        str(uuid4()),
                        action="select",
                        expected_revision=saved.revision,
                        connection_id=None,
                        verified_connections={},
                        model_selection_enabled=False,
                    )
                    self.assertEqual(result["status"], "applied")
                return await original_respond(*args, **kwargs)

            lean_bytes = b"theorem workspace_fixture : True := by\n  trivial\n"
            lean_sha = hashlib.sha256(lean_bytes).hexdigest()
            claimed = asyncio.Event()
            unknown = False
            throttled = False
            hold = False
            release = asyncio.Event()

            async def vertex_adapter(binding, **kwargs):
                async def handler(request):
                    self.assertEqual(binding.owner, fixture.owner)
                    self.assertEqual(binding.project, scope)
                    self.assertEqual(binding.connection_id, vertex)
                    self.assertEqual(binding.funding, "google_project")
                    self.assertEqual(request.headers["Authorization"], "Bearer fixture-access")
                    native = json.loads(request.content)
                    wire = hashlib.sha256(request.content).hexdigest()
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT state,wire_sha,funding,workspace_id,operation_id "
                            "FROM provider_attempts_v1 WHERE attempt_id=?",
                            (binding.attempt_id,),
                        ).fetchone()
                        self.assertEqual(
                            tuple(row),
                            (
                                "intent",
                                wire,
                                "google_project",
                                workspace.workspace_id,
                                binding.operation_id,
                            ),
                        )
                    calls.append((binding.attempt_id, binding.operation_id, wire))
                    if hold:
                        claimed.set()
                        await release.wait()
                    if throttled:
                        return httpx2.Response(
                            429,
                            headers={"retry-after": "17"},
                            json={"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}},
                        )
                    if unknown:
                        claimed.set()
                        raise httpx2.ReadTimeout(
                            "fixture unknown after physical claim", request=request
                        )
                    self.assertIn("workspace_fixture", str(native["contents"]))
                    self.assertIn(lean_sha, str(native["contents"]))
                    return httpx2.Response(
                        200,
                        json={
                            "modelVersion": binding.model,
                            "responseId": binding.attempt_id,
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [{"text": "The fixture declaration proves True."}],
                                    },
                                    "finishReason": "STOP",
                                }
                            ],
                            "usageMetadata": (
                                {
                                    "promptTokenCount": 119,
                                    "candidatesTokenCount": 2,
                                    "thoughtsTokenCount": 28,
                                    "totalTokenCount": 149,
                                }
                                if ordinary
                                else {
                                    "promptTokenCount": 100,
                                    "candidatesTokenCount": 50,
                                    "thoughtsTokenCount": 0,
                                    "cachedContentTokenCount": 0,
                                    "totalTokenCount": 150,
                                }
                            ),
                        },
                    )

                return await dispatch_vertex(
                    binding, **kwargs, transport=httpx2.MockTransport(handler)
                )

            def events(response):
                self.assertEqual(response.status_code, 200, response.text)
                return [
                    json.loads(line.removeprefix("data: "))
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]

            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(cloud_auth, "current_principal", real_current_principal),
                patch.object(
                    cloud_workspaces,
                    "workspace_for_subject",
                    side_effect=lambda subject, *args, **kwargs: (
                        workspace if subject == fixture.owner else foreign_workspace
                    ),
                ),
                patch.object(chat, "respond_workspace", side_effect=race_selection),
                patch.object(chat, "dispatch_openai", side_effect=adapter),
                patch.object(chat, "dispatch_vertex", side_effect=vertex_adapter),
                patch.object(
                    lean_explorer,
                    "_retrieve",
                    side_effect=lambda url: (lean_bytes, "text/plain", url),
                ),
                patch.object(chat, "configuration", side_effect=AssertionError("Legacy config")),
                patch.object(chat, "auth_context", side_effect=AssertionError("Legacy auth")),
                patch.object(
                    cloud_research,
                    "start_provider_attempt",
                    side_effect=AssertionError("Legacy billing"),
                ),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=application),
                    base_url="http://localhost:9999",
                    headers={"Origin": "http://localhost:9999"},
                ) as client:
                    prefix = "/api/ai/providers"
                    unauthenticated = await client.get("/api/chat/config")
                    self.assertEqual(unauthenticated.status_code, 401)
                    client.cookies.set("sigma_session", fixture.raw)
                    inventory = await client.get(prefix)
                    self.assertEqual(inventory.status_code, 200, inventory.text)
                    if ordinary:
                        self.assertTrue(registration.store.explicit_only)
                        self.assertTrue(inventory.json()["explicit_selection"])
                        self.assertIsNone(inventory.json()["effective_connection_id"])
                        no_auto = await client.post(
                            prefix + "/select",
                            json={
                                "operation_id": str(uuid4()),
                                "expected_revision": inventory.json()["revision"],
                                "connection_id": None,
                            },
                        )
                        self.assertEqual(no_auto.json()["status"], "rejected")
                        self.assertEqual(no_auto.json()["error_code"], "invalid_selection")
                        no_choice = await client.get("/api/chat/config")
                        self.assertFalse(no_choice.json()["available"])
                        self.assertEqual(calls, [])
                    selected = await client.post(
                        prefix + "/select",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": inventory.json()["revision"],
                            "connection_id": sponsor,
                        },
                    )
                    self.assertEqual(selected.status_code, 200, selected.text)
                    self.assertEqual(selected.json()["status"], "applied")
                    catalog = await client.get(f"{prefix}/{sponsor}/models")
                    self.assertEqual(catalog.status_code, 200, catalog.text)
                    preference = await client.put(
                        f"{prefix}/{sponsor}/preferences",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": catalog.json()["revision"],
                            "model_id": "gpt-6.1-sol",
                            "thinking_id": "high",
                        },
                    )
                    self.assertEqual(preference.status_code, 200, preference.text)
                    self.assertEqual(preference.json()["status"], "applied")
                    config = await client.get("/api/chat/config")
                    self.assertEqual(config.status_code, 200, config.text)
                    self.assertTrue(config.json()["available"])
                    self.assertEqual(config.json()["binding"], sponsor)
                    self.assertEqual(config.json()["mode"], "api_key")
                    opened = await client.post("/api/chat/session")
                    self.assertEqual(opened.status_code, 200, opened.text)
                    common = {
                        "conversation_id": opened.json()["conversation_id"],
                        "model": "gpt-6.1-sol",
                        "reasoning_effort": "high",
                        "expected_binding": sponsor,
                        "research_objective": "Workspace fixture question",
                    }
                    turn = {
                        **common,
                        "operation_id": str(uuid4()),
                        "speaker": "ai_1",
                        "messages": [{"speaker": "human", "text": "Workspace fixture question"}],
                    }
                    first = events(await client.post("/api/chat/turn", json=turn))
                    self.assertEqual(
                        first[-1], {"type": "complete", "text": "Workspace fixture reply"}
                    )
                    replay = events(await client.post("/api/chat/turn", json=turn))
                    self.assertEqual(replay[-1], first[-1])
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0][1], turn["operation_id"])
                    changed = await client.post(
                        "/api/chat/turn", json={**turn, "research_objective": "Changed input"}
                    )
                    if changed.status_code == 200:
                        self.assertEqual(events(changed)[-1]["type"], "error")
                    else:
                        self.assertIn(changed.status_code, (400, 409, 422))
                    self.assertEqual(len(calls), 1)
                    review = {
                        **common,
                        "operation_id": str(uuid4()),
                        "messages": [
                            {"speaker": "ai_1", "text": "Workspace fixture question"},
                            {"speaker": "ai_2", "text": "Workspace fixture reply"},
                        ],
                    }
                    response = await client.post("/api/chat/supervisor", json=review)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(
                        response.json(), chat_supervisor.parse_assessment(json.dumps(assessment))
                    )
                    duplicate = await client.post("/api/chat/supervisor", json=review)
                    self.assertEqual(duplicate.status_code, 200, duplicate.text)
                    self.assertEqual(duplicate.json(), response.json())
                    self.assertEqual(len(calls), 2)
                    self.assertEqual(
                        {call[1] for call in calls}, {turn["operation_id"], review["operation_id"]}
                    )
                    self.assertEqual(
                        {op for _, op in policies}, {turn["operation_id"], review["operation_id"]}
                    )
                    await fixture.select_gemini()
                    # The same real selection store is shared by both registrations;
                    # a project-specific grant must not authorize workspace inference.
                    vertex_config = await client.get("/api/chat/config")
                    self.assertEqual(vertex_config.status_code, 200, vertex_config.text)
                    self.assertEqual(vertex_config.json()["binding"], vertex)
                    self.assertEqual(vertex_config.json()["mode"], "gemini")
                    self.assertTrue(vertex_config.json()["registered"])
                    stale = await client.post(
                        "/api/chat/turn", json={**turn, "operation_id": str(uuid4())}
                    )
                    if stale.status_code == 200:
                        self.assertEqual(events(stale)[-1]["type"], "error")
                    else:
                        self.assertIn(stale.status_code, (400, 409, 422))
                    self.assertEqual(len(calls), 2)
                    dossier = await client.post("/api/explorelean/dossiers", json={})
                    self.assertEqual(dossier.status_code, 201, dossier.text)
                    dossier_id = dossier.json()["id"]
                    formal = lean_explorer.DEFAULT_PATH
                    selected_source = await client.post(
                        f"/api/explorelean/dossiers/{dossier_id}/scope",
                        json={"formal_path": formal, "declaration": "workspace_fixture"},
                    )
                    self.assertEqual(selected_source.status_code, 200, selected_source.text)
                    analysis = {
                        "operation_id": str(uuid4()),
                        "expected_binding": vertex,
                        "model": fixture.selected_model,
                        "reasoning_effort": "high",
                        "formal_path": formal,
                        "declaration": "workspace_fixture",
                        "dossier_id": dossier_id,
                        "include_guide": False,
                        "include_announcement": False,
                    }
                    if ordinary:
                        # Literal IAM denial on the fresh non-generation grant check.
                        fixture.iam_http_denied = True
                        try:
                            rejected = await client.post("/api/explorelean/analyze", json=analysis)
                            if rejected.status_code == 200:
                                self.assertEqual(events(rejected)[-1]["type"], "error")
                            else:
                                self.assertIn(rejected.status_code, (400, 409, 503))
                            self.assertEqual(len(calls), 2)
                        finally:
                            fixture.iam_http_denied = False
                        analysis["operation_id"] = str(uuid4())
                        stale_once = True
                        rejected = await client.post("/api/explorelean/analyze", json=analysis)
                        if rejected.status_code == 200:
                            self.assertEqual(events(rejected)[-1]["type"], "error")
                        else:
                            self.assertIn(rejected.status_code, (400, 409, 503))
                        self.assertFalse(stale_once)
                        self.assertEqual(len(calls), 2)
                        with cloud_research._transaction() as db:
                            self.assertIsNone(
                                db.execute(
                                    "SELECT 1 FROM provider_attempts_v1 WHERE operation_id=?",
                                    (analysis["operation_id"],),
                                ).fetchone()
                            )
                        # Recommit using the same real signed-in HTTP application.
                        # Do not nest the fixture helper's separate ASGI middleware
                        # and workspace patches inside this two-user scenario.
                        inventory = await client.get(prefix)
                        self.assertEqual(inventory.status_code, 200, inventory.text)
                        chosen = await client.post(
                            prefix + "/select",
                            json={
                                "operation_id": str(uuid4()),
                                "expected_revision": inventory.json()["revision"],
                                "connection_id": vertex,
                            },
                        )
                        self.assertEqual(chosen.status_code, 200, chosen.text)
                        self.assertEqual(chosen.json()["status"], "applied")
                        config = await client.get("/api/chat/config")
                        self.assertEqual(config.json()["binding"], vertex)
                    else:
                        with patch.object(
                            registration,
                            "_vertex_scope_verifier",
                            side_effect=project_source.verifies_scope,
                        ):
                            rejected = await client.post("/api/explorelean/analyze", json=analysis)
                            if rejected.status_code == 200:
                                self.assertEqual(events(rejected)[-1]["type"], "error")
                            else:
                                self.assertIn(rejected.status_code, (400, 409, 503))
                        self.assertEqual(len(calls), 2)
                    analysis["operation_id"] = str(uuid4())
                    result = events(await client.post("/api/explorelean/analyze", json=analysis))[
                        -1
                    ]
                    self.assertEqual(result["type"], "complete", result)
                    self.assertTrue(result["saved"])
                    self.assertEqual(result["text"], "The fixture declaration proves True.")
                    self.assertEqual(result["sources"][0]["sha256"], lean_sha)
                    with patch(
                        "sigma.workspace_inference_ingress.selection",
                        side_effect=AssertionError("Replay must not consult provider selection."),
                    ) as select:
                        replay = events(
                            await client.post("/api/explorelean/analyze", json=analysis)
                        )[-1]
                        switched = {
                            "expected_binding": vertex,
                            "model": fixture.selected_model,
                            "reasoning_effort": "high",
                        }
                        recovered_turn = events(
                            await client.post("/api/chat/turn", json={**turn, **switched})
                        )[-1]
                        self.assertEqual(recovered_turn, first[-1])
                        recovered_review = await client.post(
                            "/api/chat/supervisor", json={**review, **switched}
                        )
                        self.assertEqual(recovered_review.status_code, 200)
                        self.assertEqual(recovered_review.json(), response.json())
                        recovered_analysis = events(
                            await client.post(
                                "/api/explorelean/analyze",
                                json={
                                    **analysis,
                                    "expected_binding": sponsor,
                                    "model": "gpt-6.1-sol",
                                },
                            )
                        )[-1]
                        self.assertEqual(recovered_analysis, result)
                        # Mutate the retrieved packet after the initial source read.
                        # Replay must recheck it before returning an accepted result.
                        original_packet = lean_explorer.analysis_packet
                        for dossier in (dossier_id, None):
                            reads = 0

                            def changed_packet(*args, **kwargs):
                                nonlocal reads
                                reads += 1
                                packet, sources, selected = original_packet(*args, **kwargs)
                                if reads > 1:
                                    packet += "\nChanged source evidence"
                                return packet, sources, selected

                            with patch.object(
                                lean_explorer, "analysis_packet", side_effect=changed_packet
                            ):
                                changed = events(
                                    await client.post(
                                        "/api/explorelean/analyze",
                                        json={**analysis, "dossier_id": dossier},
                                    )
                                )[-1]
                            self.assertEqual(reads, 2)
                            self.assertEqual(changed["type"], "error")
                            self.assertIn("source changed", changed["error"].lower())
                        select.assert_not_called()
                    self.assertEqual(replay, result)
                    self.assertEqual(len(calls), 3)
                    saved = await client.get(f"/api/explorelean/dossiers/{dossier_id}")
                    self.assertEqual(len(saved.json()["entries"]), 1)
                    with cloud_research._transaction() as db:
                        for attempt, operation, wire in calls:
                            row = db.execute(
                                "SELECT state,conflict,wire_sha,operation_id,observed_input,"
                                "observed_output,charged_units FROM provider_attempts_v1 "
                                "WHERE attempt_id=?",
                                (attempt,),
                            ).fetchone()
                            reproduced = ordinary and operation == analysis["operation_id"]
                            expected_usage = (119, 30) if reproduced else (100, 50)
                            self.assertEqual(
                                tuple(row)[:6], ("settled", 0, wire, operation, *expected_usage)
                            )
                            self.assertGreater(row["charged_units"], 0)
                            if reproduced:
                                receipt = db.execute(
                                    "SELECT r.cached_input_tokens,r.reasoning_output_tokens "
                                    "FROM provider_receipt_evidence_v1 r "
                                    "JOIN provider_attempts_v1 a ON r.attempt_id=a.attempt_id "
                                    "AND r.digest=a.receipt_digest WHERE a.attempt_id=?",
                                    (attempt,),
                                ).fetchone()
                                self.assertEqual(tuple(receipt), (None, 28))
                                self.assertEqual(
                                    row["charged_units"],
                                    cloud_research._money_units(Decimal("0.0004035"), upward=True),
                                )
                            joined = db.execute(
                                "SELECT j.job_kind,j.project_id,j.workspace_id,a.call_limit,"
                                "a.result,a.result_sha,c.status,c.amount_usd,a.cost_limit_units "
                                "FROM admitted_workspace_operations_v1 a "
                                "JOIN jobs j ON j.session_id=a.job_id "
                                "JOIN calls c ON c.session_id=a.job_id "
                                "WHERE a.operation_id=? AND a.workspace_id=?",
                                (operation, workspace.workspace_id),
                            ).fetchone()
                            self.assertEqual(
                                tuple(joined)[:4], ("workspace", scope, workspace.workspace_id, 1)
                            )
                            original_budget = budgets[operation]
                            assert original_budget.cost_limit is not None
                            self.assertEqual(
                                joined["cost_limit_units"],
                                cloud_research._ceiling_units(original_budget.cost_limit),
                            )
                            self.assertIsNotNone(joined["result"])
                            self.assertTrue(joined["result_sha"])
                            self.assertEqual(joined["status"], "usage_estimated")
                            self.assertEqual(
                                joined["amount_usd"] > 0, operation != analysis["operation_id"]
                            )
                    application.state.registered_workspace_budget_policy = None
                    missing = {**analysis, "operation_id": str(uuid4())}
                    denied = await client.post("/api/explorelean/analyze", json=missing)
                    if denied.status_code == 200:
                        self.assertEqual(events(denied)[-1]["type"], "error")
                    else:
                        self.assertIn(denied.status_code, (400, 503))
                    application.state.registered_workspace_budget_policy = policy
                    self.assertEqual(len(calls), 3)
                    with cloud_research._transaction() as db:
                        self.assertIsNone(
                            db.execute(
                                "SELECT 1 FROM admitted_workspace_operations_v1 WHERE operation_id=?",
                                (missing["operation_id"],),
                            ).fetchone()
                        )
                    foreign_connection = opaque_connection_id(
                        foreign_subject,
                        "chatgpt_sponsored",
                        f"cloud_service_api_key:{foreign_workspace.subject_hash}",
                    )
                    self.assertEqual(cloud_auth.resolve_session(foreign_raw), principal)
                    self.assertIsNotNone(
                        cloud_auth.verified_provider_session_generation(foreign_raw)
                    )
                    self.assertIs(cloud_auth.current_principal, real_current_principal)
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=application),
                        base_url="http://localhost:9999",
                        cookies={"sigma_session": foreign_raw},
                        headers={"Origin": "http://localhost:9999"},
                    ) as other:
                        other_inventory = await other.get(prefix)
                        self.assertEqual(other_inventory.status_code, 200, other_inventory.text)
                        chosen = await other.post(
                            prefix + "/select",
                            json={
                                "operation_id": str(uuid4()),
                                "expected_revision": other_inventory.json()["revision"],
                                "connection_id": foreign_connection,
                            },
                        )
                        self.assertEqual(chosen.status_code, 200, chosen.text)
                        self.assertEqual(chosen.json()["status"], "applied")
                        other_catalog = await other.get(f"{prefix}/{foreign_connection}/models")
                        self.assertEqual(other_catalog.status_code, 200, other_catalog.text)
                        chosen = await other.put(
                            f"{prefix}/{foreign_connection}/preferences",
                            json={
                                "operation_id": str(uuid4()),
                                "expected_revision": other_catalog.json()["revision"],
                                "model_id": "gpt-6.1-sol",
                                "thinking_id": "high",
                            },
                        )
                        self.assertEqual(chosen.status_code, 200, chosen.text)
                        self.assertEqual(chosen.json()["status"], "applied")
                        foreign_config = await other.get("/api/chat/config")
                        self.assertEqual(foreign_config.status_code, 200, foreign_config.text)
                        self.assertEqual(foreign_config.json()["binding"], foreign_connection)
                        inaccessible = await other.get(f"/api/explorelean/dossiers/{dossier_id}")
                        self.assertGreaterEqual(inaccessible.status_code, 400)
                        denied = await other.post(
                            "/api/explorelean/analyze",
                            json={
                                **analysis,
                                "expected_binding": foreign_connection,
                                "model": "gpt-6.1-sol",
                            },
                        )
                        if denied.status_code == 200:
                            self.assertEqual(events(denied)[-1]["type"], "error")
                        else:
                            self.assertGreaterEqual(denied.status_code, 400)
                        self.assertEqual(len(calls), 3)
                    hold = True
                    interrupted = {**analysis, "operation_id": str(uuid4())}
                    waiter = asyncio.create_task(
                        client.post("/api/explorelean/analyze", json=interrupted)
                    )
                    try:
                        await asyncio.wait_for(claimed.wait(), timeout=10)
                        waiter.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await asyncio.wait_for(waiter, timeout=5)
                    finally:
                        release.set()
                        if not waiter.done():
                            waiter.cancel()
                        await asyncio.gather(waiter, return_exceptions=True)
                        hold = False
                        claimed.clear()
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT state,token_hold,held_units FROM provider_attempts_v1 "
                            "WHERE operation_id=?",
                            (interrupted["operation_id"],),
                        ).fetchone()
                        self.assertEqual(row["state"], "unknown")
                        self.assertGreater(row["token_hold"], 0)
                        self.assertGreater(row["held_units"], 0)
                    before = list(calls)
                    retry = await client.post("/api/explorelean/analyze", json=interrupted)
                    if retry.status_code == 200:
                        self.assertEqual(events(retry)[-1]["type"], "error")
                    else:
                        self.assertIn(retry.status_code, (400, 409, 503))
                    self.assertEqual(calls, before)
                    if ordinary:
                        throttled = True
                        rate_limited = {**analysis, "operation_id": str(uuid4())}
                        result = events(
                            await client.post("/api/explorelean/analyze", json=rate_limited)
                        )[-1]
                        self.assertEqual(result["type"], "error")
                        self.assertIn("429", result["error"])
                        self.assertEqual(len(calls), len(before) + 1)
                        before = list(calls)
                        retry = await client.post("/api/explorelean/analyze", json=rate_limited)
                        self.assertEqual(events(retry)[-1]["type"], "error")
                        self.assertEqual(calls, before)
                        with cloud_research._transaction() as db:
                            row = db.execute(
                                "SELECT state,held_units FROM provider_attempts_v1 WHERE operation_id=?",
                                (rate_limited["operation_id"],),
                            ).fetchone()
                            self.assertEqual(row["state"], "unknown")
                            self.assertGreater(row["held_units"], 0)
                        inventory = await client.get(prefix)
                        self.assertEqual(inventory.json()["requested_connection_id"], vertex)
                        throttled = False
                    unknown = True
                    failed = {**analysis, "operation_id": str(uuid4())}
                    failure = events(await client.post("/api/explorelean/analyze", json=failed))[-1]
                    self.assertEqual(failure["type"], "error", failure)
                    self.assertTrue(claimed.is_set())
                    before = list(calls)
                    retry = await client.post("/api/explorelean/analyze", json=failed)
                    if retry.status_code == 200:
                        self.assertEqual(events(retry)[-1]["type"], "error")
                    else:
                        self.assertIn(retry.status_code, (400, 409, 503))
                    self.assertEqual(calls, before)
                    with cloud_research._transaction() as db:
                        row = db.execute(
                            "SELECT state,token_hold,held_units FROM provider_attempts_v1 "
                            "WHERE operation_id=?",
                            (failed["operation_id"],),
                        ).fetchone()
                        self.assertEqual(row["state"], "unknown")
                        self.assertGreater(row["token_hold"], 0)
                        self.assertGreater(row["held_units"], 0)
                    saved = await client.get(f"/api/explorelean/dossiers/{dossier_id}")
                    self.assertEqual(len(saved.json()["entries"]), 1)
                    if ordinary:
                        # Seed a separate synthetic legacy sponsored charge, not
                        # a change to any accepted operation's immutable evidence.
                        prior_job = uuid4().hex
                        now = cloud_research._now()
                        with cloud_research._transaction() as db:
                            db.execute(
                                "INSERT INTO jobs(session_id,workspace_id,project_id,idempotency_key,"
                                "status,created_at,updated_at) VALUES(?,?,?,?,'terminal',?,?)",
                                (prior_job, workspace.workspace_id, scope, prior_job, now, now),
                            )
                            db.execute(
                                "INSERT INTO calls(call_id,session_id,workspace_id,amount_usd,"
                                "status,token_reservation,created_at,updated_at) "
                                "VALUES(?,?,?,?, 'usage_estimated',0,?,?)",
                                (uuid4().hex, prior_job, workspace.workspace_id, 5, now, now),
                            )
                        op = WorkspaceOperation(
                            workspace.workspace_id,
                            "chat_turn",
                            str(uuid4()),
                            turn["conversation_id"],
                            "a" * 64,
                        )
                        with patch.object(
                            cloud_auth, "current_principal", return_value=fixture.principal
                        ):
                            # Google funding does not consume sponsored dollars.
                            self.assertEqual(
                                (await ordinary_policy.workspace(fixture.browser, op)).call_limit, 1
                            )
                            with patch.dict(os.environ, {"SIGMA_CLOUD_USER_TOKEN_BUDGET": "1"}):
                                with self.assertRaises(ProviderLimitError) as common_limit:
                                    await ordinary_policy.workspace(fixture.browser, op)
                                self.assertEqual(
                                    common_limit.exception.availability()["scope"], "shared"
                                )
                        inventory = await client.get(prefix)
                        chosen = await client.post(
                            prefix + "/select",
                            json={
                                "operation_id": str(uuid4()),
                                "expected_revision": inventory.json()["revision"],
                                "connection_id": sponsor,
                            },
                        )
                        self.assertEqual(chosen.json()["status"], "applied")
                        with patch.object(
                            cloud_auth, "current_principal", return_value=fixture.principal
                        ):
                            with self.assertRaises(ProviderLimitError) as exhausted:
                                await ordinary_policy.workspace(fixture.browser, op)
                            self.assertEqual(
                                exhausted.exception.availability()["code"], "sponsored_allowance"
                            )
                            self.assertEqual(
                                exhausted.exception.availability()["scope"], "provider"
                            )
                        denied = await client.post(
                            "/api/chat/turn", json={**turn, "operation_id": str(uuid4())}
                        )
                        if denied.status_code == 200:
                            self.assertEqual(events(denied)[-1]["type"], "error")
                        else:
                            self.assertIn(denied.status_code, (400, 409, 503))
                        self.assertEqual(calls, before)
                        unchanged = await client.get(prefix)
                        self.assertEqual(unchanged.json()["requested_connection_id"], sponsor)
                        self.assertEqual(unchanged.json()["effective_connection_id"], sponsor)
                        self.assertTrue(unchanged.json()["explicit_selection"])
                    legacy_config = {
                        "available": True,
                        "models": [{"id": "gpt-6.1-sol", "efforts": ["high"]}],
                    }
                    with patch.object(api, "_PROVIDER_RELEASE_READY", False):
                        denied = await client.get("/api/chat/config")
                        self.assertEqual(denied.status_code, 503)
                    with (
                        patch.object(api, "_PROVIDER_RELEASE_READY", False),
                        patch.object(application.state, "provider_registration", None),
                        patch.object(application.state, "provider_registration_enabled", False),
                        patch.object(chat, "configuration", return_value=legacy_config),
                        patch.object(
                            chat, "respond", return_value="Legacy fixture reply"
                        ) as legacy,
                    ):
                        config = await client.get("/api/chat/config")
                        self.assertEqual(config.json(), legacy_config)
                        legacy_turn = {
                            key: value
                            for key, value in turn.items()
                            if key not in ("operation_id", "expected_binding")
                        }
                        result = events(await client.post("/api/chat/turn", json=legacy_turn))
                        self.assertEqual(
                            result[-1], {"type": "complete", "text": "Legacy fixture reply"}
                        )
                        legacy.assert_awaited_once()
                    self.assertEqual(calls, before)
        finally:
            try:
                if hasattr(fixture, "google"):
                    await fixture.google.client.aclose()
                    fixture.google.tmp.cleanup()
            finally:
                fixture.doCleanups()


if __name__ == "__main__":
    unittest.main()
