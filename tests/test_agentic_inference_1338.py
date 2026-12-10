"""Detached B2 strategy-role migration; actual B1 mock transports, no live requests."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx
import httpx2

from sigma import agentic
from sigma.inference_adapter import (
    CredentialLease,
    IncompleteInference,
    InferenceBinding,
    dispatch_openai,
)
from sigma.inference_vertex import VertexCapability, dispatch_vertex
from sigma.projects import ProjectError, initialize_project, inspect_project


class AgenticRoutes(unittest.IsolatedAsyncioTestCase):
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
            patch.object(agentic, "dispatch_openai", side_effect=openai_route),
            patch.object(agentic, "dispatch_vertex", side_effect=vertex_route),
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
                    patch.object(agentic, "dispatch_vertex", side_effect=negative_route),
                    patch.object(agentic, "dispatch_openai", new_callable=AsyncMock) as fallback,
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
