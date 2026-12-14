"""Offline managed workspace handler routing, never provider network."""

import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import ExitStack, asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
from starlette.responses import JSONResponse

from sigma import (
    chat,
    cloud_research,
    provider_native_claims,
    provider_openai_authority,
    provider_registration,
)
from sigma.openai_connection import AuthContext
from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope
from sigma.provider_workspace_operations import WorkspaceOperation


class ManagedWorkspaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_exact_handler_and_claim_selection(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        registration = provider_registration.ProviderRegistration(
            Path(directory.name), bounded_vertex_admission=True
        )
        browser = BrowserAuthority("owner", "generation", "proof")
        scope = CatalogScope("owner", "connection", "openai", "principal", None, None, "g", "v")
        personal = SelectedProvider(
            "connection",
            "chatgpt",
            "openai",
            "model",
            "high",
            scope,
            "1",
            "1",
            "chatgpt",
        )
        sponsored = replace(personal, kind="chatgpt_sponsored")
        vertex = replace(
            personal,
            kind="gemini",
            family="vertex",
            scope=replace(scope, family="vertex", billing_project="p", location="global"),
            transport_mode="gemini",
        )
        workspace = SimpleNamespace(workspace_id="workspace")
        operation = WorkspaceOperation(
            workspace.workspace_id, "chat_turn", str(uuid4()), str(uuid4()), "a" * 64, "b" * 64
        )
        live = object()
        credential = AuthContext(
            mode="chatgpt", status="connected", token="fixture", identity="principal"
        )
        for route, selected in (
            ("native_personal", personal),
            ("native_sponsored", sponsored),
            ("registered", vertex),
            ("registered", replace(sponsored, transport_mode="api_key")),
            ("unavailable", personal),
            ("stale", personal),
            ("rotated", sponsored),
            ("revision", personal),
            ("denied", sponsored),
            ("missing_claim", personal),
            ("foreign_claim", sponsored),
            ("wrong_funding", personal),
            ("unsettled", personal),
            ("receipt_denied", sponsored),
            ("receipt_changed", personal),
        ):
            with self.subTest(route=route):
                reads = []

                @asynccontextmanager
                async def writer(kind, *, reads=reads, route=route):
                    reads.append(kind)
                    yield AuthContext(
                        mode=credential["mode"],
                        status=credential["status"],
                        identity=credential["identity"],
                        token=(
                            "rotated"
                            if route == "rotated" and len(reads) == 2
                            else credential["token"]
                        ),
                    )

                @contextmanager
                def selection_writer(*args, route=route):
                    if route == "revision":
                        raise ValueError("stale")
                    yield

                registered = AsyncMock(return_value="registered")
                attempt = cloud_research.ProviderAttempt(
                    "job" if selected.kind == "chatgpt_sponsored" else "",
                    "call" if selected.kind == "chatgpt_sponsored" else "",
                    selected.model,
                    native_funding=(
                        "sponsored"
                        if selected.kind == "chatgpt_sponsored" or route == "wrong_funding"
                        else "personal"
                    ),
                    native_claim=(
                        workspace.workspace_id,
                        operation.operation_id,
                        "foreign" if route == "foreign_claim" else browser.owner,
                        "c" * 64,
                    ),
                )
                claim = Mock(return_value=None if route == "missing_claim" else attempt)

                async def native(*, selected=selected, route=route, **kwargs):
                    launch = kwargs["native_launch"]
                    self.assertIsInstance(launch.credential, AuthContext)
                    self.assertEqual(dict(launch.credential), dict(credential))
                    self.assertEqual(launch.credential["token"], credential["token"])
                    self.assertNotIn(credential["token"], repr(launch.credential))
                    self.assertEqual(
                        (kwargs["model"], kwargs["reasoning_effort"]), ("model", "high")
                    )
                    self.assertEqual(launch.sponsored, selected.kind == "chatgpt_sponsored")
                    handle = await launch.claim({"model": "model"}, 1200)
                    handle.dispatched = True
                    handle.settled = route != "unsettled"
                    return "native"

                selection = AsyncMock(return_value=selected)
                if route == "unavailable":
                    selection.side_effect = ProjectError(
                        "Select an authorized provider connection."
                    )
                elif route == "stale":
                    selection.return_value = replace(selected, selection_revision="2")
                completion = Mock(return_value={"text": "native"})
                if route == "receipt_denied":
                    completion.side_effect = ProjectError("Native receipt proof rejected.")
                elif route == "receipt_changed":
                    completion.return_value = {"text": "different"}
                role = Mock(return_value=nullcontext(live))
                if route == "denied":
                    role.side_effect = ProjectError("Provider authorization revoked.")
                with (
                    patch.object(registration, "managed_launch_selection", selection),
                    patch.object(
                        provider_openai_authority,
                        "credential_fence",
                        side_effect=lambda _browser, kind: writer(kind),
                    ),
                    patch.object(
                        provider_openai_authority,
                        "sponsored_plan_credential_fence",
                        side_effect=lambda _browser: writer("chatgpt_sponsored"),
                    ),
                    patch.object(provider_openai_authority, "context_scope", return_value=scope),
                    patch.object(
                        provider_registration, "verified_workspace", return_value=workspace
                    ),
                    patch.object(provider_registration, "role_fence", role),
                    patch.object(
                        provider_registration,
                        "locked_job_quota",
                        return_value=SimpleNamespace(workspace=workspace),
                    ),
                    patch.object(
                        registration.store, "dispatch_fence", side_effect=selection_writer
                    ),
                    patch.object(provider_native_claims, "complete_native_workspace", completion),
                    patch.object(chat, "respond", side_effect=native) as respond,
                    patch.object(chat, "auth_context", side_effect=AssertionError("ambient auth")),
                ):

                    async def invoke(selected=selected, claim=claim, registered=registered):
                        return await registration.managed_workspace_response(
                            browser,
                            selected,
                            operation=operation,
                            speaker="ai_1",
                            messages=[{"speaker": "human", "text": "fixture"}],
                            research_objective="",
                            native_claim=claim,
                            registered_handler=registered,
                        )

                    if route == "registered":
                        self.assertEqual(await invoke(), "registered")
                        registered.assert_awaited_once()
                        respond.assert_not_awaited()
                        claim.assert_not_called()
                        completion.assert_not_called()
                        self.assertEqual(reads, [])
                    elif route.startswith("native_"):
                        self.assertEqual(await invoke(), "native")
                        registered.assert_not_awaited()
                        respond.assert_awaited_once()
                        claim.assert_called_once_with(
                            live,
                            selected,
                            operation.operation_id,
                            {"model": "model"},
                            1200,
                            operation=operation,
                        )
                        self.assertEqual(reads, [selected.kind, selected.kind])
                        completion.assert_called_once_with(
                            browser, operation, attempt, text="native"
                        )
                    else:
                        with self.assertRaises(ProjectError):
                            await invoke()
                        registered.assert_not_awaited()
                        if route in (
                            "missing_claim",
                            "foreign_claim",
                            "wrong_funding",
                            "unsettled",
                            "receipt_denied",
                            "receipt_changed",
                        ):
                            claim.assert_called_once()
                        else:
                            claim.assert_not_called()
                        if route in ("receipt_denied", "receipt_changed"):
                            completion.assert_called_once_with(
                                browser, operation, attempt, text="native"
                            )
                        else:
                            completion.assert_not_called()
                        if route in ("unavailable", "stale"):
                            respond.assert_not_awaited()
                            self.assertEqual(reads, [])

    async def test_native_transport_claim_precedes_send_and_settles_original_handle(self):
        from sigma import login_activity

        model = chat.DEFAULT_MODEL
        credential = AuthContext(
            mode="chatgpt", status="connected", token="fixture", identity="fixture"
        )
        raw = {
            "status": "completed",
            "model": model,
            "output_text": "native result",
            "usage": {
                "input_tokens": 40,
                "output_tokens": 10,
                "input_tokens_details": {"cached_tokens": 0},
            },
        }
        for funding in ("personal", "sponsored"):
            with self.subTest(funding=funding):
                sponsored = funding == "sponsored"
                attempt = cloud_research.ProviderAttempt(
                    "job" if sponsored else "",
                    "call" if sponsored else "",
                    model,
                    native_claim=("workspace", str(uuid4()), "owner", "c" * 64),
                    native_funding=funding,
                )
                payloads = []

                async def claim(payload, limit, *, attempt=attempt, payloads=payloads):
                    self.assertFalse(attempt.dispatched)
                    self.assertEqual(limit, chat.MAX_OUTPUT_TOKENS)
                    self.assertNotIn("max_output_tokens", payload)
                    payloads.append(chat.response_body(payload))
                    return attempt

                def send(request, *, attempt=attempt, payloads=payloads):
                    self.assertTrue(attempt.dispatched)
                    self.assertEqual(request.headers["Authorization"], "Bearer fixture")
                    self.assertEqual(request.content, payloads[0])
                    self.assertTrue(json.loads(request.content)["stream"])
                    return httpx.Response(200, content=b"fixture")

                client = httpx.AsyncClient(transport=httpx.MockTransport(send))
                with (
                    patch.object(chat.httpx, "AsyncClient", return_value=client),
                    patch.object(
                        chat,
                        "models",
                        return_value={
                            "connection": {"status": "connected"},
                            "models": [{"id": model, "availability": "available"}],
                        },
                    ),
                    patch.object(chat, "completed", return_value=raw),
                    patch.object(login_activity, "require_execution_access"),
                    patch.object(chat, "auth_context", side_effect=AssertionError("ambient auth")),
                    patch.object(
                        chat.model_dispatch,
                        "private_response_if_selected",
                        side_effect=AssertionError("worker fallback"),
                    ),
                    patch.object(
                        cloud_research,
                        "start_provider_attempt",
                        side_effect=AssertionError("legacy reserve"),
                    ),
                    patch.object(cloud_research, "settle_provider_attempt") as settle,
                    patch.object(cloud_research, "finish_provider_attempt") as finish,
                ):
                    text = await chat.respond(
                        speaker="ai_1",
                        messages=[{"speaker": "human", "text": "fixture"}],
                        conversation_id=str(uuid4()),
                        model=model,
                        reasoning_effort="high",
                        native_launch=chat.NativeChatLaunch(
                            credential, model, "high", sponsored, claim
                        ),
                    )
                self.assertEqual(text, "native result")
                self.assertEqual(len(payloads), 1)
                settle.assert_called_once_with(attempt, raw)
                finish.assert_called_once_with(attempt)

    async def test_native_chat_history_precedes_current_selection_and_registered_replay(self):
        from sigma import api, provider_workspace_operations, workspace_inference_ingress

        browser = BrowserAuthority("owner", "generation", "proof")
        registration = Mock()
        conversation = str(uuid4())
        operation_id = str(uuid4())
        operation = WorkspaceOperation(
            "workspace", "chat_turn", operation_id, conversation, "a" * 64, "b" * 64
        )
        historical = {"text": "saved native result"}
        for binding in (None, "other-payer"):
            body = api.ChatTurnRequest(
                operation_id=operation_id,
                expected_binding=binding,
                conversation_id=conversation,
                speaker="ai_1",
                messages=[api.ChatMessageRequest(speaker="human", text="fixture")],
                model="gemini-fixture",
                reasoning_effort="high",
            )
            with (
                patch.object(
                    api, "_provider_execution_context", return_value=(registration, browser)
                ),
                patch.object(
                    workspace_inference_ingress, "operation_intent", return_value=operation
                ) as intent,
                patch.object(
                    provider_native_claims, "replay_native_workspace", return_value=historical
                ) as native_replay,
                patch.object(
                    provider_workspace_operations, "replay_workspace"
                ) as registered_replay,
                patch.object(
                    workspace_inference_ingress, "selection", new_callable=AsyncMock
                ) as select,
                patch.object(chat, "respond", new_callable=AsyncMock) as respond,
            ):
                response = await api.chat_turn_view(body, Mock())
                events = [
                    json.loads(chunk.removeprefix("data: "))
                    async for chunk in response.body_iterator
                    if isinstance(chunk, str) and chunk.startswith("data: ")
                ]
                self.assertEqual(events[-1], {"type": "complete", "text": historical["text"]})
                intent.assert_called_once_with(
                    browser,
                    kind="chat_turn",
                    operation_id=operation_id,
                    resource_id=conversation,
                    semantic_input=body.model_dump(),
                )
                native_replay.assert_called_once_with(
                    browser, operation, resource_fence=nullcontext
                )
                registered_replay.assert_not_called()
                select.assert_not_awaited()
                respond.assert_not_awaited()
                registration.managed_launch_selection.assert_not_called()

        with (
            patch.object(api, "_provider_execution_context", return_value=(registration, browser)),
            patch.object(workspace_inference_ingress, "operation_intent", return_value=operation),
            patch.object(
                provider_native_claims,
                "replay_native_workspace",
                side_effect=ProjectError("Native receipt unavailable."),
            ),
            patch.object(provider_workspace_operations, "replay_workspace") as registered_replay,
            patch.object(
                workspace_inference_ingress, "selection", new_callable=AsyncMock
            ) as select,
        ):
            with self.assertRaises(ProjectError):
                await api.chat_turn_view(body, Mock())
            registered_replay.assert_not_called()
            select.assert_not_awaited()

    async def test_managed_startup_http_uses_one_explicit_selection_without_provider_calls(self):
        from fastapi import FastAPI

        from sigma import api, cloud_auth, cloud_workspaces, personal_browser, setup_configuration
        from sigma.provider_router import ProviderSnapshot, SelectedTransportMode, VerifiedSession
        from sigma.provider_routing import ConnectionOption, ModelEvidence, ReviewedCapability

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        application = FastAPI()
        application.exception_handlers.update(api.app.exception_handlers)
        application.add_api_route("/api/chat/config", api.chat_configuration_view, methods=["GET"])
        browser = BrowserAuthority("owner", "generation", "proof")
        principal = cloud_auth.Principal("owner", "owner@example.invalid", "member")
        workspace = SimpleNamespace(
            workspace_id="workspace",
            verified_subject=browser.owner,
            guest=False,
            email=principal.email,
            path=root,
        )
        cfg = cloud_auth.Config(
            True,
            "fixture-client",
            "fixture-secret",
            "http://test",
            principal.email,
            root / "access.sqlite3",
            None,
            True,
        )
        options = (
            ConnectionOption(browser.owner, "sponsor", "chatgpt_sponsored", "available", True),
            ConnectionOption(browser.owner, "personal", "chatgpt", "available", True),
            ConnectionOption(browser.owner, "vertex", "gemini", "available", True),
        )
        scopes = {
            "sponsor": CatalogScope(
                browser.owner, "sponsor", "openai", "sponsor-principal", None, None, "g", "v"
            ),
            "personal": CatalogScope(
                browser.owner, "personal", "openai", "personal-principal", None, None, "g", "v"
            ),
            "vertex": CatalogScope(
                browser.owner, "vertex", "vertex", "vertex-principal", "billing", "global", "g", "v"
            ),
        }
        modes: dict[str, SelectedTransportMode] = {
            "sponsor": "chatgpt",
            "personal": "chatgpt",
            "vertex": "gemini",
        }
        capability = ReviewedCapability("model", "Fixture", (("high", "High"),), True, True)
        unavailable = {"sponsor"}

        def fixture_fence(_browser, _cache, **kwargs):
            @asynccontextmanager
            async def fence(session: VerifiedSession, connection_id: str | None):
                scoped = tuple(
                    replace(option, health="unavailable")
                    if option.connection_id in unavailable
                    or (option.kind != "gemini" and not kwargs.get("legacy_native_selection"))
                    else option
                    for option in options
                )
                scope = scopes[connection_id] if connection_id is not None else None
                rows = (
                    ((capability, ModelEvidence(scope, "model", True, True, "available")),)
                    if scope is not None
                    else ()
                )
                yield ProviderSnapshot(
                    session.owner,
                    session.generation,
                    scoped,
                    True,
                    False,
                    None,
                    scope,
                    rows,
                    modes[connection_id] if connection_id is not None else None,
                )

            return fence

        with (
            patch.dict(
                os.environ,
                {
                    "SIGMA_MOCK_AUTH": "",
                    "SIGMA_LOCAL_AUTO_ADMIN": "",
                    "SIGMA_LOCAL_REGISTERED_EXECUTION": "",
                },
            ),
            patch.object(api, "_MANAGED_LOCAL_RELEASE_READY", True),
            patch.object(cloud_auth, "config", return_value=cfg),
            patch.object(cloud_auth, "current_principal", return_value=principal),
            patch.object(cloud_auth, "resolve_session", return_value=principal),
            patch.object(cloud_auth, "_raw_session", return_value=browser.proof),
            patch.object(
                cloud_auth, "verified_provider_session_generation", return_value=browser.generation
            ),
            patch.object(cloud_auth, "_local_sponsored_test_mode", return_value=False),
            patch.object(cloud_workspaces, "account_scoping_enabled", return_value=True),
            patch.object(cloud_workspaces, "current", return_value=workspace),
            patch.object(personal_browser, "enabled", return_value=False),
            patch.object(setup_configuration, "gemini_configured", return_value=True),
            patch.object(setup_configuration, "gemini_configuration_issues", return_value=()),
            patch.object(provider_registration, "make_snapshot_fence", side_effect=fixture_fence),
            patch.object(
                provider_native_claims,
                "reserve_native_workspace",
                side_effect=AssertionError("no inference reservation"),
            ) as reserve,
            patch.object(chat, "respond", side_effect=AssertionError("no paid call")) as respond,
            patch.object(chat, "auth_context", side_effect=AssertionError("no ambient fallback")),
        ):
            # The production entrypoint, not the diagnostic helper, mounts
            # all three actual authorities with no operator activation flag.
            with patch.object(setup_configuration, "gemini_configured", return_value=False):
                native_only = FastAPI()
                api._compose_local_provider_registration(native_only)
                self.assertFalse(
                    getattr(native_only.state, "provider_registration_enabled", False)
                )
                self.assertIsNone(
                    getattr(native_only.state, "managed_native_session_reservation", None)
                )
            with patch.object(provider_native_claims, "require_native_session_reservation", None):
                incomplete = FastAPI()
                with self.assertRaisesRegex(RuntimeError, "authority is incomplete"):
                    api._compose_local_provider_registration(incomplete)
                self.assertFalse(
                    getattr(incomplete.state, "provider_registration_enabled", False)
                )
            api._compose_local_provider_registration(application)
            registration = application.state.provider_registration
            self.assertTrue(registration.managed_local_candidate)
            self.assertIs(application.state.managed_native_workspace_claim, reserve)
            self.assertIs(
                application.state.managed_legacy_project_claim,
                provider_native_claims.reserve_legacy_project_attempt,
            )
            self.assertIs(
                application.state.managed_native_session_reservation,
                provider_native_claims.require_native_session_reservation,
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application),
                base_url="http://test",
                headers={"origin": "http://test"},
            ) as client:
                prefix = "/api/ai/providers"

                async def inventory():
                    response = await client.get(prefix)
                    self.assertEqual(response.status_code, 200, response.text)
                    return response.json()

                async def configure():
                    response = await client.get("/api/chat/config")
                    self.assertEqual(response.status_code, 200, response.text)
                    return response.json()

                # Unchosen never falls back to another available payer.
                initial = await inventory()
                self.assertIsNone(initial["effective_connection_id"])
                self.assertFalse((await configure())["available"])
                unavailable.clear()
                current = await inventory()
                self.assertEqual(current["effective_connection_id"], "sponsor")
                self.assertEqual(registration.store.initialize(browser.owner).requested, "sponsor")
                self.assertEqual((await inventory())["revision"], current["revision"])
                self.assertFalse((await configure())["available"])  # no reviewed model choice yet

                for connection in ("sponsor", "personal", "vertex"):
                    response = await client.put(
                        prefix + f"/{connection}/preferences",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": "0",
                            "model_id": "model",
                            "thinking_id": "high",
                        },
                    )
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json()["status"], "applied")
                    if connection != "sponsor":
                        response = await client.post(
                            prefix + "/select",
                            json={
                                "operation_id": str(uuid4()),
                                "expected_revision": current["revision"],
                                "connection_id": connection,
                            },
                        )
                        self.assertEqual(response.status_code, 200, response.text)
                        self.assertEqual(response.json()["status"], "applied")
                        current = await inventory()
                    config = await configure()
                    self.assertEqual(config["binding"], connection)
                    self.assertEqual(config["mode"], modes[connection])
                    self.assertEqual(config["native_chat_only"], connection != "vertex")
                    if connection != "vertex":
                        # A native choice cannot be handed to the bounded
                        # project/supervisor/Lean engine or an alternate payer.
                        with self.assertRaises(ProjectError):
                            await registration.workspace_selection(browser)
                    else:
                        self.assertEqual(
                            (await registration.workspace_selection(browser)).connection_id,
                            connection,
                        )

                unavailable.add("vertex")
                self.assertIsNone((await inventory())["effective_connection_id"])
                self.assertFalse((await configure())["available"])
                unavailable.clear()
                stale = await client.post(
                    prefix + "/select",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": initial["revision"],
                        "connection_id": "personal",
                    },
                )
                self.assertEqual(stale.status_code, 409)
                self.assertEqual((await inventory())["effective_connection_id"], "vertex")
                response = await client.post(
                    prefix + "/select",
                    json={
                        "operation_id": str(uuid4()),
                        "expected_revision": current["revision"],
                        "connection_id": None,
                        "model_selection_enabled": False,
                    },
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json()["status"], "applied")
                self.assertIsNone((await inventory())["effective_connection_id"])
                self.assertFalse((await configure())["available"])
                self.assertFalse(
                    registration.store.initialize(browser.owner).model_selection_enabled
                )
            reserve.assert_not_called()
            respond.assert_not_awaited()

    async def test_native_supervisor_http_claim_settlement_and_replay(self):
        from fastapi import FastAPI

        from sigma import (
            api,
            chat_supervisor,
            cloud_auth,
            cloud_workspaces,
            login_activity,
            provider_workspace_operations,
            research_sessions,
            workspace_inference_ingress,
        )
        from sigma.provider_admission import FencedQuota
        from sigma.provider_lifecycle import FencedRole

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        database = root / "ledger.sqlite"
        auth = sqlite3.connect(":memory:")
        self.addCleanup(auth.close)
        auth.execute("BEGIN IMMEDIATE")
        browser = BrowserAuthority("owner", "generation", "proof")
        principal = cloud_auth.Principal("owner", "owner@example.invalid", "member")
        live = FencedRole(principal, auth)
        workspace = cloud_workspaces.Workspace(
            "workspace", "hash", root, principal.email, browser.owner
        )
        quota = FencedQuota(workspace, False, False, 200_000_000, 200_000_000, 200, None, True)
        registration = provider_registration.ProviderRegistration(
            root, bounded_vertex_admission=True, managed_local_candidate=True
        )
        scope = CatalogScope("owner", "connection", "openai", "principal", None, None, "g", "v")
        model = chat.DEFAULT_MODEL
        personal = SelectedProvider(
            "connection", "chatgpt", "openai", model, "high", scope, "1", "1", "chatgpt"
        )
        sponsor = replace(personal, kind="chatgpt_sponsored")
        vertex = replace(
            personal,
            kind="gemini",
            family="vertex",
            scope=replace(scope, family="vertex", billing_project="p", location="global"),
            transport_mode="gemini",
        )
        application = FastAPI()
        application.exception_handlers.update(api.app.exception_handlers)
        application.add_api_route(
            "/api/chat/supervisor", api.chat_supervisor_view, methods=["POST"]
        )
        application.state.local_provider_connector = True
        application.state.managed_native_workspace_claim = (
            provider_native_claims.reserve_native_workspace
        )
        credential = AuthContext(
            mode="chatgpt", status="connected", token="fixture", identity="principal"
        )

        @asynccontextmanager
        async def writer(*args):
            yield credential

        assessment = {
            "rubric": dict(chat_supervisor.RUBRIC),
            "assessment": "Fixture observation",
            "action": "continue",
            "recipient": None,
            "guidance": "",
            "breakthrough_candidate": False,
            "breakthrough_invalidated": False,
        }
        text = json.dumps(assessment)
        expected = chat_supervisor.parse_assessment(text)
        raw = {
            "status": "completed",
            "model": model,
            "output_text": text,
            "usage": {
                "input_tokens": 40,
                "output_tokens": 10,
                "input_tokens_details": {"cached_tokens": 0},
            },
        }
        sends = []

        def send(request):
            self.assertEqual(request.headers["Authorization"], "Bearer fixture")
            payload = json.loads(request.content)
            self.assertNotIn("max_output_tokens", payload)
            self.assertIn("METACOGNITIVE SUPERVISOR", payload["instructions"])
            sends.append(payload)
            return httpx.Response(200, content=b"fixture")

        # Construct the two HTTP clients separately: ASGI is the browser, and
        # the only provider transport is the local MockTransport.
        browser_client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application), base_url="http://test"
        )
        original_client = httpx.AsyncClient

        def provider_client(**kwargs):
            return original_client(transport=httpx.MockTransport(send))

        with ExitStack() as stack:
            select = stack.enter_context(
                patch.object(registration, "managed_launch_selection", new_callable=AsyncMock)
            )
            registered = stack.enter_context(
                patch.object(workspace_inference_ingress, "execute", new_callable=AsyncMock)
            )
            for patcher in (
                patch.object(
                    api, "_provider_execution_context", return_value=(registration, browser)
                ),
                patch.object(cloud_auth, "config", return_value=SimpleNamespace(local=True)),
                patch.object(
                    registration.store, "dispatch_fence", side_effect=lambda *args: nullcontext()
                ),
                patch.object(provider_openai_authority, "credential_fence", side_effect=writer),
                patch.object(
                    provider_openai_authority, "sponsored_plan_credential_fence", side_effect=writer
                ),
                patch.object(provider_openai_authority, "context_scope", return_value=scope),
                patch.object(provider_registration, "verified_workspace", return_value=workspace),
                patch.object(provider_registration, "role_fence", return_value=nullcontext(live)),
                patch.object(provider_registration, "locked_job_quota", return_value=quota),
                patch.object(provider_native_claims, "verified_workspace", return_value=workspace),
                patch.object(provider_native_claims, "role_fence", return_value=nullcontext(live)),
                patch.object(provider_native_claims, "locked_job_quota", return_value=quota),
                patch.object(
                    provider_workspace_operations, "verified_workspace", return_value=workspace
                ),
                patch.object(
                    provider_workspace_operations, "role_fence", return_value=nullcontext(live)
                ),
                patch.object(
                    workspace_inference_ingress, "verified_workspace", return_value=workspace
                ),
                patch.object(cloud_research, "_database", return_value=database),
                patch.object(
                    cloud_research, "standalone_call_reservation", return_value=(0.1, 100)
                ),
                patch.object(research_sessions, "_estimate_cost", return_value=0.02),
                patch.object(login_activity, "require_execution_access"),
                patch.object(chat.httpx, "AsyncClient", side_effect=provider_client),
                patch.object(chat, "completed", return_value=raw),
                patch.object(
                    chat,
                    "models",
                    return_value={
                        "connection": {"status": "connected"},
                        "models": [{"id": model, "availability": "available"}],
                    },
                ),
                patch.object(chat, "auth_context", side_effect=AssertionError("ambient auth")),
                patch.object(
                    cloud_research,
                    "start_provider_attempt",
                    side_effect=AssertionError("legacy reserve"),
                ),
            ):
                stack.enter_context(patcher)
            async with browser_client as client:
                for provider in (personal, sponsor):
                    select.return_value = provider
                    body = {
                        "operation_id": str(uuid4()),
                        "conversation_id": str(uuid4()),
                        "expected_binding": provider.connection_id,
                        "messages": [
                            {"speaker": "ai_1", "text": "fixture one"},
                            {"speaker": "ai_2", "text": "fixture two"},
                        ],
                        "model": model,
                        "reasoning_effort": "high",
                        "research_objective": "fixture",
                        "milestone_latched": True,
                    }
                    response = await client.post("/api/chat/supervisor", json=body)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json(), expected)
                    count = len(sends)
                    self.assertEqual(count, 1 if provider.kind == "chatgpt" else 2)
                    # Replay must not consult any current provider or claim port.
                    select.reset_mock()
                    select.side_effect = AssertionError("current selection during replay")
                    for binding in (None, "switched-provider"):
                        replay = await client.post(
                            "/api/chat/supervisor",
                            json={**body, "expected_binding": binding, "model": "other"},
                        )
                        self.assertEqual(replay.status_code, 200, replay.text)
                        self.assertEqual(replay.json(), expected)
                    changed = await client.post(
                        "/api/chat/supervisor", json={**body, "milestone_latched": False}
                    )
                    self.assertEqual(changed.status_code, 400, changed.text)
                    select.assert_not_awaited()
                    select.side_effect = None
                    self.assertEqual(len(sends), count)
                select.return_value = vertex
                registered.return_value = expected
                response = await client.post(
                    "/api/chat/supervisor", json={**body, "operation_id": str(uuid4())}
                )
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), expected)
                registered.assert_awaited_once()
                self.assertEqual(len(sends), 2)
            with cloud_research._transaction() as db:
                markers = db.execute(
                    "SELECT funding,state FROM native_workspace_claims_v1 ORDER BY rowid"
                ).fetchall()
                self.assertEqual(
                    [tuple(row) for row in markers],
                    [("personal", "usage_reported"), ("sponsored", "usage_estimated")],
                )
                self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 1)

    async def test_existing_preview_http_uses_native_structured_transport_and_exact_payer(self):
        from fastapi import FastAPI

        from sigma import (
            api,
            cloud_auth,
            login_activity,
            paper_preview_markdown,
            papers,
            projects,
            proposals,
            provider_lifecycle,
            provider_managed_legacy,
            provider_project_fence,
            provider_workspace_operations,
        )

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        path = str(root / "fixture.sigma")
        view = SimpleNamespace(project=SimpleNamespace(id="project"), path=path)
        browser = BrowserAuthority("owner", "generation", "proof")
        registration = provider_registration.ProviderRegistration(
            root, bounded_vertex_admission=True, managed_local_candidate=True
        )
        model = chat.DEFAULT_MODEL
        scope = CatalogScope("owner", "connection", "openai", "principal", None, None, "g", "v")
        personal = SelectedProvider(
            "connection", "chatgpt", "openai", model, "high", scope, "1", "1", "chatgpt"
        )
        sponsor = replace(personal, kind="chatgpt_sponsored")
        credential = AuthContext(
            mode="chatgpt", status="connected", token="fixture", identity="actual-native-identity"
        )
        workspace = SimpleNamespace(workspace_id="workspace")
        live = object()
        sponsored_attempt = cloud_research.ProviderAttempt(
            "job",
            "call",
            model,
            native_funding="sponsored",
            native_project_claim=cloud_research.NativeProjectClaimIdentity(
                "job",
                "call",
                workspace.workspace_id,
                browser.owner,
                "project",
                "fixture",
                "epoch",
                "a" * 64,
                100,
                100,
                False,
            ),
        )
        claim = Mock(side_effect=[None, sponsored_attempt])
        application = FastAPI()
        application.exception_handlers.update(api.app.exception_handlers)
        application.add_api_route(
            "/api/projects/papers/{paper_id}/markdown-preview",
            api.paper_markdown_preview_view,
            methods=["POST"],
        )
        application.state.local_provider_connector = True
        application.state.managed_legacy_project_claim = claim

        @asynccontextmanager
        async def writer(*args):
            yield credential

        sends = []

        def send(request):
            payload = json.loads(request.content)
            self.assertEqual(request.headers["Authorization"], "Bearer fixture")
            self.assertEqual(payload["model"], model)
            self.assertEqual(payload["reasoning"], {"effort": "high"})
            self.assertTrue(payload["stream"])
            self.assertNotIn("max_output_tokens", payload)
            self.assertEqual(payload["text"]["format"]["name"], "sigma_paper_preview_markdown")
            self.assertEqual(claim.call_count, len(sends) + 1)
            sends.append(payload)
            return httpx.Response(200, content=b"fixture")

        raw = {
            "status": "completed",
            "model": model,
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": '{"body":"# Fixture body"}'}],
                }
            ],
            "usage": {
                "input_tokens": 30,
                "output_tokens": 10,
                "input_tokens_details": {"cached_tokens": 0},
            },
        }
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application), base_url="http://test"
        )
        client_type = httpx.AsyncClient
        with ExitStack() as stack:
            select = stack.enter_context(
                patch.object(registration, "managed_launch_selection", new_callable=AsyncMock)
            )
            settle = stack.enter_context(patch.object(cloud_research, "settle_provider_attempt"))
            finish = stack.enter_context(patch.object(cloud_research, "finish_provider_attempt"))
            for patcher in (
                patch.object(
                    api, "_provider_execution_context", return_value=(registration, browser)
                ),
                patch.object(api, "inspect_project", return_value=view),
                patch.object(projects, "inspect_project", return_value=view),
                patch.object(paper_preview_markdown, "inspect_project", return_value=view),
                patch.object(paper_preview_markdown, "_source", return_value=({}, "Fixture body")),
                patch.object(cloud_auth, "config", return_value=SimpleNamespace(local=True)),
                patch.object(provider_openai_authority, "credential_fence", side_effect=writer),
                patch.object(
                    provider_openai_authority, "sponsored_plan_credential_fence", side_effect=writer
                ),
                patch.object(provider_openai_authority, "context_scope", return_value=scope),
                patch.object(
                    provider_workspace_operations, "verified_workspace", return_value=workspace
                ),
                patch.object(
                    provider_lifecycle,
                    "locked_job_quota",
                    return_value=SimpleNamespace(workspace=workspace),
                ),
                patch.object(provider_lifecycle, "role_fence", return_value=nullcontext(live)),
                patch.object(
                    registration.store, "dispatch_fence", side_effect=lambda *args: nullcontext()
                ),
                patch.object(provider_project_fence, "execution_locator", return_value="fixture"),
                patch.object(
                    provider_project_fence,
                    "project_admission_fence",
                    side_effect=lambda *args: nullcontext(),
                ),
                patch.object(
                    proposals,
                    "models",
                    return_value={
                        "connection": {"status": "connected", "mode": "chatgpt", "guidance": ""},
                        "models": [{"id": model, "availability": "available"}],
                    },
                ),
                patch.object(login_activity, "require_execution_access"),
                patch.object(papers, "completed", return_value=raw),
                patch.object(
                    papers.httpx,
                    "AsyncClient",
                    side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(send)),
                ),
                patch.object(
                    cloud_research,
                    "start_provider_attempt",
                    side_effect=AssertionError("ambient allowance"),
                ),
            ):
                stack.enter_context(patcher)
            async with client:
                for selected in (personal, sponsor):
                    select.return_value = selected
                    body = {
                        "path": path,
                        "expected_project_id": "project",
                        "expected_binding": selected.connection_id,
                    }
                    response = await client.post(
                        "/api/projects/papers/fixture/markdown-preview", json=body
                    )
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(response.json(), {"markdown": "# Fixture body"})
                    self.assertIsNone(provider_managed_legacy.current_native_selection())
                self.assertEqual(len(sends), 2)
                for call, selected, payload in zip(
                    claim.call_args_list, (personal, sponsor), sends, strict=True
                ):
                    self.assertEqual(call.args[:4], (live, selected, "project", path))
                    self.assertEqual(call.args[4], payload)
                    self.assertEqual(call.args[5], 14000)
                settle.assert_any_call(None, raw)
                settle.assert_any_call(sponsored_attempt, raw)
                finish.assert_called_once_with(sponsored_attempt)
                self.assertTrue(sponsored_attempt.dispatched)

                denied = await client.post(
                    "/api/projects/papers/fixture/markdown-preview",
                    json={**body, "expected_binding": "stale"},
                )
                self.assertEqual(denied.status_code, 400, denied.text)
                del application.state.managed_legacy_project_claim
                denied = await client.post(
                    "/api/projects/papers/fixture/markdown-preview", json=body
                )
                self.assertEqual(denied.status_code, 503, denied.text)
                self.assertEqual(len(sends), 2)

    async def test_research_detail_original_evidence_is_independent_of_selected_provider(self):
        from sigma import api, cloud_auth, cloud_workspaces, research_sessions

        browser = BrowserAuthority("owner", "generation", "proof")
        principal = cloud_auth.Principal("owner", "owner@example.invalid", "member")
        workspace = SimpleNamespace(
            verified_subject=principal.subject, guest=False, email=principal.email
        )
        request = Mock()
        history = {"id": "saved-session"}
        with (
            patch.object(cloud_auth, "current_principal", return_value=principal),
            patch.object(cloud_workspaces, "current", return_value=workspace),
            patch.object(cloud_auth, "_raw_session", return_value=browser.proof),
            patch.object(BrowserAuthority, "verify", return_value=browser),
            patch.object(
                api, "_provider_execution_context", side_effect=AssertionError("payer lookup")
            ),
            patch.object(research_sessions, "get_session", return_value=history) as detail,
        ):
            self.assertEqual(
                await api.research_session_view("saved-session", "/fixture.sigma", request),
                history,
            )
            detail.assert_called_once_with("/fixture.sigma", "saved-session", browser=browser)
        with (
            patch.object(cloud_auth, "current_principal", return_value=None),
            patch.object(cloud_workspaces, "current", return_value=None),
            patch.object(BrowserAuthority, "verify") as verify,
            patch.object(research_sessions, "get_session", return_value=history) as detail,
        ):
            self.assertEqual(
                await api.research_session_view("saved-session", "/fixture.sigma", request),
                history,
            )
            detail.assert_called_once_with("/fixture.sigma", "saved-session")
            verify.assert_not_called()

    async def test_terminal_start_replay_needs_no_current_provider(self):
        from sigma import api, research_role_scheduler

        browser = BrowserAuthority("owner", "generation", "proof")
        registration = Mock()
        historical = {"id": "terminal-session", "status": "completed"}
        request = Mock()
        for binding in (None, "different-current-provider"):
            with self.subTest(binding=binding):
                body = api.ResearchStartRequest(
                    path="/fixture.sigma",
                    strategy_id="strategy",
                    expected_project_id="project",
                    idempotency_key="00000000-0000-0000-0000-000000000001",
                    expected_binding=binding,
                    expected_limits={"maximum_input_tokens_per_session": 98765},
                )
                with (
                    patch.object(
                        api, "_provider_execution_context", return_value=(registration, browser)
                    ),
                    patch.object(
                        research_role_scheduler,
                        "replay_admitted_terminal_start",
                        return_value=historical,
                    ) as replay,
                    patch.object(
                        api, "_registered_research_selection", new_callable=AsyncMock
                    ) as select,
                    patch.object(
                        api, "_registered_research_budget", new_callable=AsyncMock
                    ) as budget,
                    patch.object(api.project_collaboration, "note_artifact_author") as author,
                ):
                    self.assertEqual(await api.research_start_view(body, request), historical)
                    replay.assert_called_once()
                    select.assert_not_awaited()
                    budget.assert_not_awaited()
                    author.assert_not_called()
        body = api.ResearchStartRequest(
            path="/fixture.sigma",
            strategy_id="strategy",
            expected_project_id="project",
            idempotency_key="00000000-0000-0000-0000-000000000001",
        )
        with (
            patch.object(api, "_provider_execution_context", return_value=(registration, browser)),
            patch.object(
                research_role_scheduler, "replay_admitted_terminal_start", return_value=None
            ),
            patch.object(api, "_registered_research_selection", new_callable=AsyncMock) as select,
            patch.object(api.project_diagnostics, "append", side_effect=ProjectError("fixture")),
        ):
            response = await api.research_start_view(body, request)
            self.assertIsInstance(response, JSONResponse)
            assert isinstance(response, JSONResponse)
            self.assertEqual(response.status_code, 400)
            select.assert_not_awaited()
