"""Detached B2 strategy-role migration; actual B1 mock transports, no live requests."""

import json
import unittest
from dataclasses import replace
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, patch

import httpx
import httpx2

from sigma import agentic
from sigma.inference_adapter import CredentialLease, InferenceBinding, dispatch_openai
from sigma.inference_vertex import VertexCapability, dispatch_vertex
from sigma.projects import ProjectError, ProjectView


class AgenticRoutes(unittest.IsolatedAsyncioTestCase):
    async def test_accepted_candidate_crosses_provider_boundary(self):
        first = InferenceBinding(
            owner="owner",
            project="project",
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
            first, {"mode": "api_key", "status": "connected", "token": "synthetic"}
        )
        b.resolve.return_value = CredentialLease(second, {"access_token": "synthetic"})
        view = cast(ProjectView, SimpleNamespace(project=SimpleNamespace(id="project"), path="toy"))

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
            patch.object(agentic, "inspect_project", return_value=view),
            patch.object(agentic, "auth_context", new_callable=AsyncMock) as legacy,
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
        a.before_dispatch.assert_awaited_once()
        b.before_dispatch.assert_awaited_once()
        a.finish.assert_awaited_once()
        b.finish.assert_awaited_once()
        self.assertEqual(a.finish.await_args.args[0], first)
        self.assertEqual(b.finish.await_args.args[0], second)


if __name__ == "__main__":
    unittest.main()
