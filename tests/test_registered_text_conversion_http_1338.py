"""Real registered conversion endpoint with synthetic native provider wires only."""

import asyncio
import hashlib
import json
import unittest
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
import httpx2
from fastapi import Depends, FastAPI
from test_registered_gemini_paper_http_1341 import make_gemini_fixture

from sigma import (
    api,
    cloud_auth,
    cloud_research,
    cloud_workspaces,
    login_sessions,
    openai_connection,
    project_collaboration,
    projects,
    research_auxiliary_ingress,
    text_conversion,
    text_conversion_requests,
    text_views,
)
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.inference_vertex import dispatch_vertex_raw
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_managed_legacy import NativeLegacySelection, current_native_selection
from sigma.provider_project_fence import ExecutionIdentity
from sigma.provider_registration import ExecutionBudget
from sigma.provider_router import SelectedProvider


class RegisteredConversionHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_managed_native_personal_conversion_and_historical_replay(self):
        fixture = make_gemini_fixture()
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.google.tmp.cleanup)
        self.addAsyncCleanup(fixture.google.client.aclose)
        workspace = cloud_workspaces.current()
        assert workspace is not None
        root = workspace.path / uuid4().hex
        root.mkdir(mode=0o700)
        workspace = replace(workspace, path=root)
        token = cloud_workspaces.bind_workspace(workspace)
        self.addCleanup(cloud_workspaces.reset, token)
        view = projects.initialize_project(
            root / "native-conversion.sigma", "Native conversion", "Question"
        )
        project_collaboration.register_owner(view)
        path, project_id = view.path, view.project.id
        selected = Mock(spec=SelectedProvider)
        selected.kind = "chatgpt"
        selected.family = "openai"
        selected.connection_id = "fixture-native-personal"
        selected.model = "gpt-6-luna"
        selected.effort = "medium"
        selected.task = "text_conversion"
        operation = uuid4().hex
        source = text_views.inspect_text(path, "project")
        body = {
            "path": path,
            "scope": "project",
            "target": "markdown",
            "expected_project_id": project_id,
            "expected_binding": selected.connection_id,
            "expected_digest": source["source_digest"],
            "request_id": operation,
        }
        app = FastAPI()
        app.exception_handlers.update(api.app.exception_handlers)
        app.router.routes.extend(api.app.router.routes)
        app.state.provider_registration_enabled = True
        app.middleware("http")(cloud_auth.middleware)
        registration = Mock(managed_local_candidate=True)
        registration.managed_launch_selection = AsyncMock(return_value=selected)
        registration.managed_launch_route.return_value = "native_personal"
        credential = {
            "mode": "chatgpt",
            "status": "connected",
            "identity": "fixture-native-identity",
            "token": "fixture-native-token",
        }
        claims, sends = [], []

        def claim_port(live, selection, candidate_project, candidate_path, wire, estimate):
            self.assertEqual((candidate_project, candidate_path), (project_id, path))
            self.assertIs(selection, selected)
            self.assertEqual(estimate, 8000)
            self.assertTrue(wire["stream"])
            self.assertNotIn("max_output_tokens", wire)
            pending = text_conversion_requests.read(project_id, operation)
            assert pending is not None
            self.assertEqual(
                pending["input_sha256"],
                hashlib.sha256(wire["input"][0]["content"].encode()).hexdigest(),
            )
            claims.append(wire)
            # Personal has no Sponsored claim.

        authority = NativeLegacySelection(
            registration,
            fixture.browser,
            selected,
            project_id,
            path,
            execution=ExecutionIdentity("text_conversion", operation),
            claim_port=claim_port,
        )

        async def claim(scoped, binding, candidate_project, candidate_path, wire, estimate):
            self.assertEqual(binding, credential)
            self.assertEqual(scoped.execution, authority.execution)
            assert scoped.claim_port is not None
            with projects.project_read_lock(path):
                return scoped.claim_port(
                    Mock(), selected, candidate_project, candidate_path, wire, estimate
                )

        async def handler(request):
            self.assertIs(current_native_selection(), authority)
            self.assertEqual(len(claims), 1)
            wire = json.loads(request.content)
            self.assertEqual(wire, claims[0])
            sends.append(request)
            authored = json.loads(wire["input"][0]["content"])
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": selected.model,
                    "usage": {
                        "input_tokens": 120,
                        "output_tokens": 80,
                        "input_tokens_details": {"cached_tokens": 20},
                    },
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": json.dumps(
                                        {"body": "**" + authored["text"] + "**", "warnings": []}
                                    ),
                                }
                            ],
                        }
                    ],
                },
            )

        client_class = httpx.AsyncClient
        async with client_class(
            transport=httpx.ASGITransport(app=app),
            base_url="http://localhost:9999",
            cookies={"sigma_session": fixture.raw},
            headers={"Origin": "http://localhost:9999"},
        ) as client:
            with (
                patch.object(cloud_auth, "current_principal", fixture.real_principal),
                patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
                patch.object(
                    api, "_provider_execution_context", return_value=(registration, fixture.browser)
                ) as execution_context,
                patch.object(
                    api, "_managed_native_project_authority", return_value=authority
                ) as choose,
                patch.object(NativeLegacySelection, "resolve", return_value=credential),
                patch.object(
                    NativeLegacySelection, "claim_project_attempt", autospec=True, side_effect=claim
                ),
                patch.object(
                    text_conversion.httpx,
                    "AsyncClient",
                    side_effect=lambda **kwargs: client_class(
                        transport=httpx.MockTransport(handler), **kwargs
                    ),
                ),
                patch.object(
                    text_conversion.model_dispatch,
                    "private_response_if_selected",
                    side_effect=AssertionError("Ambient worker fallback"),
                ),
                patch.object(
                    cloud_research,
                    "start_provider_attempt",
                    side_effect=AssertionError("Ambient billing fallback"),
                ),
            ):
                endpoint = "/api/projects/text/convert"
                accepted = await client.post(endpoint, json=body)
                self.assertEqual(accepted.status_code, 200, accepted.text)
                self.assertEqual(
                    accepted.json()["markdown"]["provenance"],
                    {
                        "provider": "openai",
                        "model": selected.model,
                        "reasoning_effort": selected.effort,
                    },
                )
                assert choose.await_args is not None
                self.assertEqual(choose.await_args.kwargs["kind"], "text_conversion")
                fresh = await client.get(
                    "/api/projects/text", params={"path": path, "scope": "project"}
                )
                self.assertEqual(fresh.status_code, 200, fresh.text)
                self.assertTrue(fresh.json()["markdown"]["current"])
                registration.managed_launch_selection.assert_awaited_once_with(
                    fixture.browser, task="text_conversion"
                )
                self.assertEqual(len(sends), 1)
                choose.side_effect = AssertionError("Historical replay consulted current selection")
                replay = await client.post(
                    endpoint, json={**body, "expected_binding": "another-provider"}
                )
                self.assertEqual(replay.status_code, 200, replay.text)
                self.assertEqual(replay.json(), accepted.json())
                self.assertEqual(choose.await_count, 1)
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT * FROM registered_text_conversion_v1 "
                        "WHERE project_id=? AND operation_id=?",
                        (project_id, operation),
                    ).fetchone()
                    self.assertEqual((row["native_mode"], row["paid"]), (1, 0))
                    self.assertEqual(json.loads(row["native_receipt"])["funding"], "personal")
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)
                self.assertEqual(len(claims), 1)
                self.assertEqual(len(sends), 1)

                # Simulate logout after admission, while the middleware's
                # request-local identity still describes the original member.
                # Verify against the real auth database; do not mock role_fence.
                def revoke_after_admission(request):
                    browser = BrowserAuthority.verify(fixture.raw)
                    self.assertEqual(browser, fixture.browser)
                    principal = cloud_auth.current_principal()
                    assert principal is not None
                    self.assertEqual(principal.subject, browser.owner)
                    cfg = cloud_auth.config()
                    with cloud_auth._db(cfg) as db:
                        login_sessions.revoke(db, fixture.raw, cloud_auth._now())
                    self.assertEqual(cloud_auth.current_principal(), principal)
                    return registration, browser

                execution_context.side_effect = revoke_after_admission
                denied = await client.post(
                    endpoint, json={**body, "expected_binding": "another-provider"}
                )
                self.assertGreaterEqual(denied.status_code, 400, denied.text)
                self.assertIn("Provider session authorization changed", denied.text)
                self.assertEqual(choose.await_count, 1)
                self.assertEqual(len(claims), 1)
                self.assertEqual(len(sends), 1)
                with cloud_research._transaction() as db:
                    after = db.execute(
                        "SELECT * FROM registered_text_conversion_v1 "
                        "WHERE project_id=? AND operation_id=?",
                        (project_id, operation),
                    ).fetchone()
                    self.assertEqual(tuple(after), tuple(row))
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

    async def test_registered_conversion_two_providers_source_and_replay(self):
        fixture = make_gemini_fixture()
        await fixture.asyncSetUp()
        self.addCleanup(fixture.doCleanups)
        self.addCleanup(fixture.google.tmp.cleanup)
        self.addAsyncCleanup(fixture.google.client.aclose)
        original = cloud_workspaces.current()
        assert original is not None
        owner_root = original.path / uuid4().hex
        owner_root.mkdir(mode=0o700)
        workspace = replace(original, path=owner_root)
        owner_token = cloud_workspaces.bind_workspace(workspace)
        self.addCleanup(cloud_workspaces.reset, owner_token)
        fixture.view = projects.initialize_project(
            owner_root / "conversion.sigma",
            "Conversion fixture",
            "Question",
            research_mode="mathematical",
        )
        project_collaboration.register_owner(fixture.view)
        fixture.configure_source()
        # Expand only the synthetic checked API credential catalog. The real
        # resolver must intersect its reviewed capabilities and this evidence.
        for state in openai_connection._credential_states.values():
            if "gpt-6.1-sol" in state.known:
                state.known.add("gpt-6-luna")
        await fixture.select_gemini()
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
        catalog_fault = None
        exercised_faults = []
        rejected_operations = []
        unknown = False
        held_request = None
        claimed = asyncio.Event()
        release = asyncio.Event()
        foreign_subject = "foreign-conversion-subject"
        foreign_email = "foreign-conversion@example.invalid"
        foreign_raw = uuid4().hex
        foreign_root = workspace.path.parent / uuid4().hex
        foreign_root.mkdir(mode=0o700)
        foreign_workspace = cloud_workspaces.Workspace(
            "foreign-conversion-workspace",
            "foreign-conversion-hash",
            foreign_root,
            foreign_email,
            foreign_subject,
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
            self.assertEqual(operation, "text_conversion")
            policies.append(operation_id)
            return budget

        app.state.registered_execution_budget_policy = policy

        def record(binding, request, input_text):
            payload = json.loads(input_text)
            self.assertEqual(binding.project, project_id)
            marker = text_conversion_requests.read(project_id, binding.operation_id)
            assert marker is not None
            self.assertEqual(marker["attempt_id"], binding.attempt_id)
            self.assertEqual(marker["connection_id"], binding.connection_id)
            self.assertEqual(
                marker["input_sha256"], hashlib.sha256(input_text.encode()).hexdigest()
            )
            self.assertEqual(marker["source_digest"], text_views.digest(payload["text"]))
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
                self.assertEqual(
                    tuple(row), ("intent", binding.funding, wire, "text_conversion", 1)
                )
            sends.append((binding.attempt_id, binding.family, binding.funding, wire))
            return {
                "body": payload["text"].replace("**", "")
                if payload["target_format"] == "plain"
                else "**" + payload["text"] + "**",
                "warnings": [],
            }

        async def openai_adapter(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handler(request):
                self.assertEqual(binding.funding, "sponsored")
                body = json.loads(request.content)
                self.assertEqual(body["text"]["format"]["name"], "text_conversion")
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

            if catalog_fault is not None:
                cache = registration.cache
                # The resolver has already frozen the effective pair and its
                # exact cache evidence. Change only that evidence before the
                # real authority.before_dispatch, without changing preferences.
                matching = [
                    (scope, entry)
                    for scope, entry in cache._entries.items()
                    if scope.connection_id == binding.connection_id
                    and scope.authorization_generation == binding.authorization_generation
                ]
                self.assertEqual(len(matching), 1)
                scope, (expires, rows) = matching[0]
                self.assertTrue(cache.is_current(scope, rows))
                exercised_faults.append(catalog_fault)
                if catalog_fault == "expired":
                    with patch.object(cache, "_clock", return_value=expires):
                        return await dispatch_openai(
                            prepared, **kwargs, transport=httpx.MockTransport(handler)
                        )
                cache.invalidate(scope)
                if catalog_fault == "replaced":

                    async def replacement():
                        return tuple(row for row in rows)

                    newer = await cache.get(scope, replacement)
                    self.assertEqual(newer, rows)
                    self.assertIsNot(newer, rows)
                    self.assertTrue(cache.is_current(scope, newer))
                self.assertFalse(cache.is_current(scope, rows))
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

        def source_view(scope="project", strategy_id=None):
            principal = cloud_auth.resolve_session(fixture.raw)
            assert principal is not None
            token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
            try:
                return text_views.inspect_text(path, scope, strategy_id)
            finally:
                cloud_auth._CURRENT_PRINCIPAL.reset(token)

        def journal(operation_id):
            with cloud_research._transaction() as db:
                row = db.execute(
                    "SELECT marker,result,paid FROM registered_text_conversion_v1 "
                    "WHERE project_id=? AND operation_id=?",
                    (project_id, operation_id),
                ).fetchone()
                assert row is not None
                return tuple(row)

        def ledger():
            with cloud_research._transaction() as db:
                # The physical-attempt schema is initialized lazily. An absent
                # attempt table means no physical attempt has been claimed yet.
                if (
                    db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name='provider_attempts_v1'"
                    ).fetchone()
                    is None
                ):
                    return []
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
            patch.object(
                text_conversion, "auth_context", side_effect=AssertionError("Legacy auth")
            ),
            patch.object(
                text_conversion, "configuration", side_effect=AssertionError("Legacy config")
            ),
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
                endpoint = "/api/projects/text/convert"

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

                async def payload(connection, scope="project", strategy_id=None, target="markdown"):
                    original = source_view(scope, strategy_id)
                    return {
                        "path": path,
                        "scope": scope,
                        "strategy_id": strategy_id,
                        "target": target,
                        "expected_digest": original["source_digest"],
                        "expected_project_id": project_id,
                        "expected_binding": connection,
                        "request_id": uuid4().hex,
                    }

                async def new_strategy(title, body, fmt):
                    principal = cloud_auth.resolve_session(fixture.raw)
                    assert principal is not None
                    token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                    try:
                        strategy = projects.create_strategy(
                            path, title, body if fmt == "plain" else "Initial plain text."
                        ).project.strategies[-1]
                        if fmt == "markdown":
                            text_views.save_source(
                                path,
                                "strategy",
                                body,
                                "markdown",
                                text_views.digest(strategy.approach),
                                strategy.id,
                            )
                        return strategy.id
                    finally:
                        cloud_auth._CURRENT_PRINCIPAL.reset(token)

                def assert_paid(result, target, family, funding, index):
                    provenance = result[target]["provenance"]
                    self.assertEqual(provenance["provider"], family)
                    self.assertEqual(provenance["funding"], funding)
                    self.assertEqual(provenance["wire_sha256"], sends[index][3])
                    self.assertEqual(provenance["attempt_id"], sends[index][0])

                await select(sponsored, "gpt-6.1-sol")
                config = await client.get(
                    "/api/projects/proposals/config", params={"path": path, "purpose": "markdown"}
                )
                self.assertEqual(config.status_code, 200, config.text)
                self.assertTrue(config.json()["available"])
                self.assertEqual(
                    (config.json()["model"], config.json()["reasoning_effort"]),
                    ("gpt-6.1-sol", "high"),
                )
                # Exercise the real registered claim fence with unchanged
                # saved selection and three different stale-evidence states.
                initial_ledger = ledger()
                for fault in ("revoked", "expired", "replaced"):
                    catalog_fault = fault
                    rejected = await payload(sponsored)
                    rejected_operations.append(rejected["request_id"])
                    try:
                        denied = await client.post(endpoint, json=rejected)
                    finally:
                        catalog_fault = None
                    self.assertGreaterEqual(denied.status_code, 400, denied.text)
                    self.assertEqual(exercised_faults[-1], fault)
                    self.assertEqual(sends, [])
                    self.assertEqual(ledger(), initial_ledger)
                    self.assertIsNone(journal(rejected["request_id"])[1])
                    with cloud_research._transaction() as db:
                        self.assertEqual(db.execute("SELECT COUNT(*) FROM calls").fetchone()[0], 0)

                self.assertEqual(exercised_faults, ["revoked", "expired", "replaced"])
                first = await payload(sponsored)
                accepted = await client.post(endpoint, json=first)
                self.assertEqual(accepted.status_code, 200, accepted.text)
                answer = accepted.json()
                assert_paid(answer, "markdown", "openai", "sponsored", 0)
                provenance = answer["markdown"]["provenance"]
                self.assertEqual(
                    (provenance["model"], provenance["reasoning_effort"]),
                    ("gpt-6-luna", "medium"),
                )
                fresh = await client.get(
                    "/api/projects/text", params={"path": path, "scope": "project"}
                )
                self.assertEqual(fresh.status_code, 200, fresh.text)
                self.assertTrue(fresh.json()["markdown"]["current"])
                self.assertEqual(fresh.json()["markdown"]["provenance"], provenance)
                with cloud_research._transaction() as db:
                    actual = db.execute(
                        "SELECT model,effort,funding,state FROM provider_attempts_v1 "
                        "WHERE attempt_id=?",
                        (provenance["attempt_id"],),
                    ).fetchone()
                    self.assertEqual(
                        tuple(actual), ("gpt-6-luna", "medium", "sponsored", "settled")
                    )
                before = ledger()
                self.assertEqual(len(before), 1)
                replay = await client.post(endpoint, json=first)
                self.assertEqual(replay.status_code, 200, replay.text)
                self.assertEqual(replay.json(), answer)
                self.assertEqual(ledger(), before)
                cache = await payload(sponsored)
                hit = await client.post(endpoint, json=cache)
                self.assertEqual(hit.status_code, 200, hit.text)
                self.assertEqual(hit.json(), answer)
                self.assertEqual(journal(cache["request_id"])[2], 0)
                self.assertEqual(policies, [*rejected_operations, first["request_id"]])
                self.assertEqual(ledger(), before)
                # The free cache journal must fail closed if its original paid
                # physical receipt later becomes inconsistent; never send again.
                with cloud_research._transaction() as db:
                    db.execute(
                        "UPDATE provider_attempts_v1 SET conflict=1 WHERE attempt_id=?",
                        (sends[0][0],),
                    )
                try:
                    conflict_snapshot = ledger()
                    for request in (first, cache):
                        denied = await client.post(endpoint, json=request)
                        self.assertGreaterEqual(denied.status_code, 400, denied.text)
                    self.assertEqual(ledger(), conflict_snapshot)
                finally:
                    with cloud_research._transaction() as db:
                        db.execute(
                            "UPDATE provider_attempts_v1 SET conflict=0 WHERE attempt_id=?",
                            (sends[0][0],),
                        )

                await select(vertex, "gemini-3.5-flash")
                stale = await client.post(endpoint, json=first)
                self.assertGreaterEqual(stale.status_code, 400)
                foreign = await client.post(
                    endpoint, json={**await payload(vertex), "expected_project_id": uuid4().hex}
                )
                self.assertGreaterEqual(foreign.status_code, 400)
                self.assertEqual(ledger(), before)
                strategy = await new_strategy(
                    "Markdown source", "**Synthetic mathematics**", "markdown"
                )
                second = await payload(vertex, "strategy", strategy, "plain")
                accepted = await client.post(endpoint, json=second)
                self.assertEqual(accepted.status_code, 200, accepted.text)
                assert_paid(accepted.json(), "plain", "vertex", "google_project", 1)
                self.assertEqual(
                    source_view("strategy", strategy)["markdown"]["body"],
                    "**Synthetic mathematics**",
                )
                self.assertEqual(ledger()[:1], before)

                # Real unauthorized account, then an authorized collaborator.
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
                    principal = cloud_auth.resolve_session(fixture.raw)
                    assert principal is not None
                    token = cloud_auth._CURRENT_PRINCIPAL.set(principal)
                    try:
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
                    denied = await other.post(
                        endpoint, json={**first, "expected_binding": foreign_connection}
                    )
                    self.assertEqual(denied.status_code, 400, denied.text)
                    self.assertIn("different request", denied.text)
                    self.assertEqual(ledger(), snapshot)

                # Mutation after a real physical claim, before terminal response.
                changing = await new_strategy("Changing source", "Original research text.", "plain")
                third = await payload(vertex, "strategy", changing)
                held_request = third["request_id"]
                claimed.clear()
                release.clear()
                waiter = asyncio.create_task(client.post(endpoint, json=third))
                try:
                    await asyncio.wait_for(claimed.wait(), timeout=10)
                    self.assertEqual(ledger()[-1][4], "intent")
                    changed = await client.post(
                        "/api/projects/text/source",
                        json={
                            "path": path,
                            "scope": "strategy",
                            "strategy_id": changing,
                            "body": "New authoritative text.",
                            "format": "plain",
                            "expected_digest": third["expected_digest"],
                        },
                    )
                    self.assertEqual(changed.status_code, 200, changed.text)
                finally:
                    release.set()
                denied = await asyncio.wait_for(waiter, timeout=15)
                self.assertGreaterEqual(denied.status_code, 400, denied.text)
                self.assertEqual(ledger()[-1][4], "settled")
                self.assertIsNone(journal(third["request_id"])[1])
                current = source_view("strategy", changing)
                self.assertEqual(current["plain"]["body"], "New authoritative text.")
                self.assertIsNone(current["markdown"])

                # Explicit HTTP cancellation with an outstanding native claim.
                cancelling = await new_strategy("Cancelled source", "Cancelled original.", "plain")
                fourth = await payload(vertex, "strategy", cancelling)
                held_request = fourth["request_id"]
                claimed.clear()
                release.clear()
                waiter = asyncio.create_task(client.post(endpoint, json=fourth))
                try:
                    await asyncio.wait_for(claimed.wait(), timeout=10)
                    self.assertEqual(ledger()[-1][4], "intent")
                    waiter.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await asyncio.wait_for(waiter, timeout=10)
                finally:
                    release.set()
                    if not waiter.done():
                        waiter.cancel()
                    await asyncio.gather(waiter, return_exceptions=True)
                after_cancel = ledger()
                self.assertEqual(after_cancel[-1][4], "unknown")
                self.assertIsNone(journal(fourth["request_id"])[1])
                denied = await client.post(endpoint, json=fourth)
                self.assertGreaterEqual(denied.status_code, 400, denied.text)
                self.assertEqual(ledger(), after_cancel)
                self.assertIsNone(source_view("strategy", cancelling)["markdown"])

                # Incomplete native usage is unknown and cannot publish or replay.
                unknown = True
                held_request = None
                missing = await new_strategy("Unknown source", "Unknown original.", "plain")
                fifth = await payload(vertex, "strategy", missing)
                denied = await client.post(endpoint, json=fifth)
                self.assertGreaterEqual(denied.status_code, 400, denied.text)
                after = ledger()
                self.assertEqual(len(sends), 5)
                self.assertEqual(
                    after,
                    [
                        (*send, state, 0, 1, budget.token_limit, "terminal")
                        for send, state in zip(
                            sends,
                            ("settled", "settled", "settled", "unknown", "unknown"),
                            strict=True,
                        )
                    ],
                )
                replay = await client.post(endpoint, json=fifth)
                self.assertGreaterEqual(replay.status_code, 400, replay.text)
                self.assertEqual(ledger(), after)
                self.assertIsNone(source_view("strategy", missing)["markdown"])
                self.assertIsNone(journal(fifth["request_id"])[1])
                self.assertEqual(
                    policies,
                    [
                        *rejected_operations,
                        *[p["request_id"] for p in (first, second, third, fourth, fifth)],
                    ],
                )


if __name__ == "__main__":
    unittest.main()
