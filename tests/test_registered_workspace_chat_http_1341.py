"""Staged registered workspace HTTP acceptance.

Requires the coordinated workspace admission contract (not project admission):
request_id, expected_binding, trusted workspace budget hook and durable workspace
operation/receipt evidence. Do not publish or run against unimplemented routes.
"""

import hashlib
import json
import unittest
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI
from test_provider_sponsored_route_1340 import SponsoredRouteTests

from sigma import api, chat, chat_supervisor, cloud_auth, cloud_research, cloud_workspaces
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.provider_registration import ExecutionBudget


class RegisteredWorkspaceChatHTTP(unittest.IsolatedAsyncioTestCase):
    async def test_registered_sponsored_turn_and_supervisor_replay(self):
        fixture = SponsoredRouteTests("test_registered_paper_rejects_inflated_output_cap")
        original_principal = cloud_auth.current_principal
        try:
            await fixture.asyncSetUp()
            workspace = cloud_workspaces.current()
            assert workspace is not None
            registration = fixture.registration
            sponsor = fixture.connection
            with cloud_research._transaction() as db:
                db.execute("DELETE FROM jobs WHERE session_id=?", (fixture.run_id,))
            budget = ExecutionBudget(
                1, 2_000_000, Decimal(10), "all_provider", Limits(30, 500000, 1000000, 4000)
            )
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

            # Proposed hook name/signature: confirm with B before publication.
            async def policy(browser, workspace_id, operation, operation_id):
                self.assertEqual(browser, fixture.browser)
                self.assertEqual(workspace_id, workspace.workspace_id)
                policies.append((operation, operation_id))
                return budget

            application.state.registered_workspace_execution_budget_policy = policy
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
                    self.assertNotEqual(binding.project, fixture.view.project.id)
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

            def events(response):
                self.assertEqual(response.status_code, 200, response.text)
                return [
                    json.loads(line.removeprefix("data: "))
                    for line in response.text.splitlines()
                    if line.startswith("data: ")
                ]

            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(cloud_auth, "current_principal", original_principal),
                patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
                patch.object(chat, "dispatch_openai", side_effect=adapter),
                patch.object(
                    chat, "dispatch_vertex", side_effect=AssertionError("Unexpected provider")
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
                        "request_id": uuid4().hex,
                        "speaker": "ai_1",
                        "messages": [{"speaker": "human", "text": "Workspace fixture question"}],
                    }
                    first = events(await client.post("/api/chat/turn", json=turn))
                    self.assertEqual(first[-1], {"type": "complete", "text": "Workspace fixture reply"})
                    replay = events(await client.post("/api/chat/turn", json=turn))
                    self.assertEqual(replay[-1], first[-1])
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0][1], turn["request_id"])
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
                        "request_id": uuid4().hex,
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
                    self.assertEqual({call[1] for call in calls}, {
                        turn["request_id"], review["request_id"]
                    })
                    self.assertEqual(len(policies), 2)
                    with cloud_research._transaction() as db:
                        for attempt, operation, wire in calls:
                            row = db.execute(
                                "SELECT state,conflict,wire_sha,operation_id,observed_input,"
                                "observed_output,charged_units FROM provider_attempts_v1 "
                                "WHERE attempt_id=?",
                                (attempt,),
                            ).fetchone()
                            self.assertEqual(tuple(row)[:6], ("settled", 0, wire, operation, 100, 50))
                            self.assertGreater(row["charged_units"], 0)
        finally:
            fixture.doCleanups()


if __name__ == "__main__":
    unittest.main()
