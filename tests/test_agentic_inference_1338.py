"""Detached B2 strategy-role migration; actual B1 mock transports, no live requests."""

import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx
import httpx2

from sigma import agentic, agentic_evidence, proposals, strategy_inference_ingress
from sigma.inference_adapter import (
    CredentialLease,
    IncompleteInference,
    InferenceBinding,
    dispatch_openai,
)
from sigma.inference_vertex import VertexCapability, dispatch_vertex
from sigma.projects import ProjectError, initialize_project, inspect_project


class AgenticRoutes(unittest.IsolatedAsyncioTestCase):
    async def test_actual_admitted_event_loop_preserves_candidate_provenance(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "fixture.sigma", "Synthetic project", "Synthetic objective"
            )
            candidate = {
                "title": "Synthetic mechanism",
                "summary": "Test an independent mechanism.",
                "approach": "Investigate the synthetic bridge.",
                "first_tests": "Check the toy case.",
                "assumptions": "Assume the fixture.",
                "failure_modes": "Reject unsupported transfer.",
                "mechanism": "A synthetic bridge with independent conditions.",
                "evidence_boundary": "No real theorem is claimed.",
                "prior_finding_ids": [],
            }
            review = {
                "assessment": "distinct",
                "public_summary": "The toy mechanism is distinct.",
                "mechanism_comparison": "The candidate uses a different toy condition.",
                "objections": ["Check the toy boundary."],
                "missing_obligations": "No actual transfer has been established.",
                "revision_needed": False,
            }
            attempts = []
            authorities = []
            responses = []
            intents = []
            scope_events = []

            @asynccontextmanager
            async def lifecycle(identity):
                self.assertEqual(intents[-1], identity)
                attempts.append(identity)
                challenge = identity.role == "challenge"
                binding = InferenceBinding(
                    owner="owner",
                    project=view.project.id,
                    operation_id=identity.run_id,
                    attempt_id=identity.attempt_id,
                    connection_id="second" if challenge else "first",
                    family="openai",
                    kind="api_key",
                    funding="api_key",
                    inference_principal="fixture-account",
                    billing_project=None,
                    location=None,
                    authorization_generation="fixture-generation",
                    model="gpt-6.1-sol" if challenge else "gpt-6.1-luna",
                    effort="high" if challenge else "low",
                )
                authority = AsyncMock()
                authority.resolve.return_value = CredentialLease(
                    binding, {"mode": "api_key", "status": "connected", "token": "fixture-token"}
                )
                authorities.append(authority)
                yield agentic.AdmittedAgenticRoute(binding, authority)

            @asynccontextmanager
            async def run_scope(path, project_id, run_id, call_limit):
                self.assertEqual(path, view.path)
                self.assertEqual(project_id, view.project.id)
                self.assertGreaterEqual(call_limit, 2)
                scope_events.append(("enter", run_id))

                def record_intent(identity):
                    saved = agentic_evidence.get_run(path, run_id)
                    self.assertEqual(saved["steps"][-1]["attempt_id"], identity.attempt_id)
                    self.assertEqual(identity.call_index, len(intents) + 1)
                    intents.append(identity)

                try:
                    yield agentic.AdmittedAgenticRun(lifecycle, record_intent)
                finally:
                    scope_events.append(("exit", run_id))

            async def handler(request):
                payload = json.loads(request.content)
                responses.append(payload)
                challenge = len(responses) == 2
                schema = agentic.Review if challenge else agentic.Candidate
                expected = {
                    "model": "gpt-6.1-sol" if challenge else "gpt-6.1-luna",
                    "store": False,
                    "max_output_tokens": agentic.MAX_OUTPUT_TOKENS,
                    "reasoning": {"effort": "high" if challenge else "low"},
                    "instructions": agentic.CHALLENGE if challenge else agentic.EXPLORE,
                    "input": payload["input"],
                    "text": {
                        "format": {
                            "type": "json_schema",
                            "name": "strategy_challenge" if challenge else "strategy_explore",
                            "strict": True,
                            "schema": schema.model_json_schema(),
                        }
                    },
                }
                self.assertEqual(
                    request.content,
                    httpx.Request("POST", str(request.url), json=expected).content,
                )
                if challenge:
                    self.assertIn(candidate["mechanism"], payload["input"])
                return httpx.Response(
                    200,
                    json={
                        "model": payload["model"],
                        "status": "completed",
                        "output": [
                            {
                                "type": "message",
                                "content": [
                                    {
                                        "type": "output_text",
                                        "text": json.dumps(review if challenge else candidate),
                                    }
                                ],
                            }
                        ],
                        "usage": {"input_tokens": 5, "output_tokens": 7},
                    },
                )

            async def adapter(*args, **kwargs):
                return await dispatch_openai(
                    *args, **kwargs, transport=httpx.MockTransport(handler)
                )

            with (
                patch.object(agentic, "auth_context", side_effect=AssertionError("Legacy auth")),
                patch.object(
                    agentic, "configuration", side_effect=AssertionError("Legacy configuration")
                ),
                patch.object(
                    strategy_inference_ingress, "dispatch_agentic_openai", side_effect=adapter
                ),
            ):
                events = [
                    event
                    async for event in agentic.agentic_events(
                        view.path,
                        expected_binding="first",
                        expected_project_id=view.project.id,
                        admitted_run_scope=run_scope,
                    )
                ]
            self.assertEqual(events[-1]["type"], "run.completed")
            self.assertEqual(intents, attempts)
            self.assertEqual(
                scope_events, [("enter", events[-1]["run_id"]), ("exit", events[-1]["run_id"])]
            )
            self.assertEqual([item.role for item in attempts], ["explore", "challenge"])
            self.assertEqual(len({item.attempt_id for item in attempts}), 2)
            self.assertEqual({item.run_id for item in attempts}, {events[-1]["run_id"]})
            self.assertEqual(len(responses), 2)
            for authority in authorities:
                authority.before_dispatch.assert_awaited_once()
                authority.finish.assert_awaited_once()
            self.assertEqual(events[-1]["provenance"]["model"], "gpt-6.1-luna")
            accepted = proposals.accepted_provenance(events[-1]["receipt"], view.path)
            self.assertEqual(accepted.model, "gpt-6.1-luna")
            record = agentic_evidence.get_run(view.path, events[-1]["run_id"])
            self.assertEqual(record["terminal"]["status"], "completed")
            self.assertEqual(
                [step["provider"]["model"] for step in record["steps"]],
                ["gpt-6.1-luna", "gpt-6.1-sol"],
            )
            self.assertEqual(inspect_project(view.path).project, view.project)

    async def test_registered_pre_admission_denial_does_not_write_evidence(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "fixture.sigma", "Synthetic project", "Synthetic objective"
            )
            before = agentic_evidence.list_runs(view.path)

            @asynccontextmanager
            async def denied(*args):
                raise ProjectError("Funding denied.")
                yield  # pragma: no cover

            with patch.object(agentic, "save_evidence") as save:
                events = [
                    event
                    async for event in agentic.agentic_events(view.path, admitted_run_scope=denied)
                ]
                self.assertEqual(events[-1]["type"], "run.failed")
                self.assertIn("Funding denied", events[-1]["summary"])
                save.assert_not_called()
                self.assertTrue(agentic._gate.acquire(blocking=False))
                try:
                    events = [
                        event
                        async for event in agentic.agentic_events(
                            view.path, admitted_run_scope=denied
                        )
                    ]
                    self.assertEqual(events[-1]["type"], "run.failed")
                    save.assert_not_called()
                finally:
                    agentic._gate.release()
            self.assertEqual(agentic_evidence.list_runs(view.path), before)

    async def test_registered_cancel_during_scope_entry_does_not_write_evidence(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "fixture.sigma", "Synthetic project", "Synthetic objective"
            )
            entered = asyncio.Event()
            closed = asyncio.Event()

            @asynccontextmanager
            async def waiting(*args):
                entered.set()
                try:
                    await asyncio.Event().wait()
                    raise AssertionError("Unexpected funding")
                    yield  # pragma: no cover
                finally:
                    closed.set()

            with patch.object(agentic, "save_evidence") as save:
                events = agentic.agentic_events(view.path, admitted_run_scope=waiting)
                task = asyncio.create_task(anext(events))
                try:
                    await asyncio.wait_for(entered.wait(), timeout=5)
                    task.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await task
                    self.assertTrue(closed.is_set())
                    save.assert_not_called()
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    await events.aclose()
            self.assertTrue(agentic._gate.acquire(blocking=False))
            agentic._gate.release()
            self.assertEqual(agentic_evidence.list_runs(view.path), [])

    async def test_registered_post_admission_failure_retains_evidence(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "fixture.sigma", "Synthetic project", "Synthetic objective"
            )

            @asynccontextmanager
            async def funded(*args):
                yield agentic.AdmittedAgenticRun(AsyncMock(), AsyncMock())

            with patch.object(agentic, "context_for", side_effect=ProjectError("Fixture failure")):
                events = [
                    event
                    async for event in agentic.agentic_events(view.path, admitted_run_scope=funded)
                ]
            self.assertEqual(events[-1]["type"], "run.failed")
            saved = agentic_evidence.get_run(view.path, events[-1]["run_id"])
            self.assertEqual(saved["terminal"]["status"], "failed")
            self.assertEqual(saved["provider"]["name"], "per-attempt")

    async def test_owned_run_scope_closes_on_generator_disconnect(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "fixture.sigma", "Synthetic project", "Synthetic objective"
            )
            closed = []

            @asynccontextmanager
            async def run_scope(path, project_id, run_id, call_limit):
                def unexpected(*args):
                    raise AssertionError("No physical attempt should be started.")

                try:
                    yield agentic.AdmittedAgenticRun(unexpected, unexpected)
                finally:
                    saved = agentic_evidence.get_run(path, run_id)
                    closed.append(saved["terminal"]["status"])

            with patch.object(agentic, "auth_context", side_effect=AssertionError("Legacy auth")):
                events = agentic.agentic_events(view.path, admitted_run_scope=run_scope)
                started = await anext(events)
                self.assertEqual(started["type"], "run.started")
                await events.aclose()
            self.assertEqual(closed, ["cancelled"])

    async def test_accepted_candidate_crosses_provider_boundary(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        view = initialize_project(
            Path(directory.name) / "fixture.json", "Synthetic project", "Synthetic objective"
        )
        first = InferenceBinding(
            owner="owner",
            project=view.project.id,
            operation_id="strategy-run",
            attempt_id="explore-attempt",
            connection_id="openai-connection",
            family="openai",
            kind="api_key",
            funding="api_key",
            inference_principal="openai-account",
            billing_project=None,
            location=None,
            authorization_generation="generation-a",
            model="gpt-6.1-sol",
            effort="high",
        )
        second = replace(
            first,
            attempt_id="challenge-attempt",
            connection_id="vertex-connection",
            family="vertex",
            kind="gemini",
            funding="google_project",
            inference_principal="google-account",
            billing_project="synthetic-project",
            location="global",
            authorization_generation="generation-b",
            model="gemini-3.5-flash",
        )
        capability = VertexCapability(
            second.connection_id, second.model, "global", "high", "HIGH", (second.model,), True
        )
        candidate = {
            "title": "Synthetic mechanism",
            "summary": "Test an independent mechanism.",
            "approach": "Investigate the synthetic bridge.",
            "first_tests": "Check the toy case.",
            "assumptions": "Assume the fixture.",
            "failure_modes": "Reject unsupported transfer.",
            "mechanism": "A synthetic bridge with independent conditions.",
            "evidence_boundary": "No real theorem is claimed.",
            "prior_finding_ids": [],
        }
        review = {
            "assessment": "distinct",
            "public_summary": "The toy mechanism is distinct.",
            "mechanism_comparison": "The candidate uses a different toy condition.",
            "objections": ["Check the toy boundary."],
            "missing_obligations": "No actual transfer has been established.",
            "revision_needed": False,
        }
        a, b = AsyncMock(), AsyncMock()
        a.resolve.return_value = CredentialLease(
            first, {"mode": "api_key", "status": "connected", "token": "fixture-secret-openai-942"}
        )
        b.resolve.return_value = CredentialLease(
            second, {"access_token": "fixture-secret-vertex-942"}
        )

        async def openai_response(request):
            self.assertIn("Synthetic objective", request.content.decode())
            self.assertEqual(json.loads(request.content)["model"], first.model)
            return httpx.Response(
                200,
                json={
                    "model": first.model,
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": json.dumps(candidate)}],
                        }
                    ],
                    "usage": {"input_tokens": 5, "output_tokens": 7},
                },
            )

        async def vertex_response(request):
            self.assertIn(candidate["mechanism"], request.content.decode())
            self.assertNotIn(first.connection_id, request.content.decode())
            self.assertEqual(b.before_dispatch.await_args.args[0].body, request.content)
            return httpx2.Response(
                200,
                json={
                    "responseId": "synthetic-review",
                    "modelVersion": second.model,
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": json.dumps(review)}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 5,
                        "candidatesTokenCount": 7,
                        "totalTokenCount": 12,
                    },
                },
            )

        async def openai_route(*args, **kwargs):
            return await dispatch_openai(
                *args, **kwargs, transport=httpx.MockTransport(openai_response)
            )

        async def vertex_route(*args, **kwargs):
            return await dispatch_vertex(
                *args, **kwargs, transport=httpx2.MockTransport(vertex_response)
            )

        with (
            patch.object(
                agentic, "auth_context", side_effect=ProjectError("Old provider disconnected")
            ) as legacy,
            patch.object(
                strategy_inference_ingress, "dispatch_agentic_openai", side_effect=openai_route
            ),
            patch.object(strategy_inference_ingress, "dispatch_vertex", side_effect=vertex_route),
        ):
            result = await agentic._invoke(
                "explore",
                {"objective": "Synthetic objective"},
                {},
                {},
                view,
                route=agentic.AdmittedAgenticRoute(first, a),
            )
            self.assertIsInstance(result, agentic.Candidate)
            # Old connection not supplied to the next role, only accepted semantics.
            a.resolve.side_effect = ProjectError("Old provider disconnected")
            checked = await agentic._invoke(
                "challenge",
                {"candidate": result.model_dump()},
                {},
                {},
                view,
                route=agentic.AdmittedAgenticRoute(second, b, capability),
            )
            self.assertIsInstance(checked, agentic.Review)
            self.assertEqual(checked.model_dump(), review)
            legacy.assert_not_awaited()
            with self.assertRaisesRegex(ProjectError, "Project changed"):
                await agentic._invoke(
                    "challenge",
                    {},
                    {},
                    {},
                    view,
                    route=agentic.AdmittedAgenticRoute(
                        replace(second, project="foreign"), b, capability
                    ),
                )
        self.assertEqual(inspect_project(view.path).project, view.project)
        a.resolve.assert_awaited_once()
        a.before_dispatch.assert_awaited_once()
        b.before_dispatch.assert_awaited_once()
        a.finish.assert_awaited_once()
        b.finish.assert_awaited_once()
        self.assertEqual(a.finish.await_args.args[0], first)
        self.assertEqual(b.finish.await_args.args[0], second)

        # Exercise actual SDK loss/rejection without accessing the old account
        # or accepting partial evidence. Each physical attempt has its own ID.
        for scenario, message in (
            ("lost", "Could not reach the selected provider"),
            ("timeout", "timed out"),
            ("rejected", "selected provider rejected"),
            ("incomplete", "Provider returned incomplete output"),
        ):
            with self.subTest(scenario=scenario):
                binding = replace(second, attempt_id=f"negative-{scenario}")
                authority = AsyncMock()
                authority.resolve.return_value = CredentialLease(
                    binding, {"access_token": "fixture-secret-vertex-942"}
                )

                async def negative_response(request, scenario=scenario, binding=binding):
                    if scenario == "lost":
                        raise httpx2.ReadError("private-provider-detail", request=request)
                    if scenario == "timeout":
                        raise httpx2.ReadTimeout("private-provider-detail", request=request)
                    if scenario == "rejected":
                        return httpx2.Response(
                            403,
                            json={
                                "error": {
                                    "code": 403,
                                    "message": "private-provider-detail",
                                    "status": "PERMISSION_DENIED",
                                }
                            },
                        )
                    return httpx2.Response(
                        200,
                        json={
                            "responseId": "synthetic-incomplete",
                            "modelVersion": binding.model,
                            "candidates": [
                                {
                                    "content": {
                                        "role": "model",
                                        "parts": [{"text": json.dumps(review)}],
                                    },
                                    "finishReason": "MAX_TOKENS",
                                }
                            ],
                            "usageMetadata": {
                                "promptTokenCount": 5,
                                "candidatesTokenCount": 7,
                                "totalTokenCount": 12,
                            },
                        },
                    )

                async def negative_route(*args, **kwargs):
                    return await dispatch_vertex(
                        *args, **kwargs, transport=httpx2.MockTransport(negative_response)
                    )

                with (
                    patch.object(
                        strategy_inference_ingress, "dispatch_vertex", side_effect=negative_route
                    ),
                    patch.object(
                        strategy_inference_ingress,
                        "dispatch_agentic_openai",
                        new_callable=AsyncMock,
                    ) as fallback,
                    patch.object(
                        agentic,
                        "auth_context",
                        side_effect=ProjectError("Old provider disconnected"),
                    ) as legacy,
                    self.assertRaisesRegex(ProjectError, message) as error,
                ):
                    await agentic._invoke(
                        "challenge",
                        {"candidate": result.model_dump()},
                        {},
                        {},
                        view,
                        route=agentic.AdmittedAgenticRoute(binding, authority, capability),
                    )
                if scenario == "incomplete":
                    self.assertIsInstance(error.exception, IncompleteInference)
                    assert isinstance(error.exception, IncompleteInference)
                    self.assertEqual(error.exception.reason, "MAX_TOKENS")
                    self.assertEqual(json.loads(error.exception.partial_text), review)
                self.assertNotIn("private-provider-detail", str(error.exception))
                fallback.assert_not_awaited()
                legacy.assert_not_called()
                authority.before_dispatch.assert_awaited_once()
                authority.finish.assert_awaited_once()
                actual, receipt, claim = authority.finish.await_args.args
                self.assertEqual(actual, binding)
                self.assertEqual(claim, authority.before_dispatch.await_args.args[2])
                self.assertEqual(
                    receipt.state, "terminal" if scenario == "incomplete" else "unknown"
                )
                self.assertEqual(inspect_project(view.path).project, view.project)


if __name__ == "__main__":
    unittest.main()
