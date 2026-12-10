"""B3 actual paper-stage dispatch over offline B1 adapters."""

import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import httpx
import httpx2
from pydantic import BaseModel

from sigma import paper_inference, papers
from sigma.inference_adapter import CredentialLease, InferenceBinding
from sigma.inference_vertex import VertexCapability
from sigma.projects import ProjectError


class Answer(BaseModel):
    result: str


OPENAI = InferenceBinding(
    owner="owner",
    project="project",
    operation_id="paper",
    attempt_id="review",
    connection_id="old",
    family="openai",
    kind="chatgpt_sponsored",
    funding="sponsored",
    inference_principal="old-account",
    billing_project=None,
    location=None,
    authorization_generation="generation",
    model="gpt-6.1-sol",
    effort="high",
)
VERTEX = replace(
    OPENAI,
    attempt_id="write",
    connection_id="new",
    family="vertex",
    kind="gemini",
    funding="google_project",
    inference_principal="new-account",
    billing_project="synthetic-project",
    location="global",
    model="gemini-3.5-flash",
)
CAPABILITY = VertexCapability(
    VERTEX.connection_id, VERTEX.model, "global", "high", "HIGH", (VERTEX.model,), True
)


class PaperInferenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_structured_entrypoint_switches_provider(self):
        old = AsyncMock()
        new = AsyncMock()
        old.resolve.return_value = CredentialLease(
            OPENAI, {"mode": "api_key", "status": "connected", "token": "synthetic"}
        )
        new.resolve.return_value = CredentialLease(VERTEX, {"access_token": "synthetic"})

        async def openai(request):
            self.assertEqual(request.content, old.before_dispatch.await_args.args[0].body)
            return httpx.Response(
                200,
                json={
                    "model": OPENAI.model,
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "content": [
                                {"type": "output_text", "text": '{"result":"review accepted"}'}
                            ],
                        }
                    ],
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            )

        async def vertex(request):
            self.assertEqual(request.content, new.before_dispatch.await_args.args[0].body)
            self.assertIn("review accepted", request.content.decode())
            self.assertIn("Write from accepted review", request.content.decode())
            self.assertNotIn("old-account", request.content.decode())
            return httpx2.Response(
                200,
                json={
                    "responseId": "synthetic",
                    "modelVersion": VERTEX.model,
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [{"text": '{"result":"section accepted"}'}],
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 100,
                        "candidatesTokenCount": 30,
                        "thoughtsTokenCount": 10,
                        "totalTokenCount": 140,
                    },
                },
            )

        routes = iter(
            [
                paper_inference.PaperRoute(
                    OPENAI, old, openai_transport=httpx.MockTransport(openai)
                ),
                paper_inference.PaperRoute(
                    VERTEX, new, CAPABILITY, vertex_transport=httpx2.MockTransport(vertex)
                ),
            ]
        )

        async def resolve(project, path, schema_name):
            self.assertEqual(project, "project")
            self.assertIn(schema_name, {"sigma_fixture_review", "sigma_fixture_write"})
            return next(routes)

        with (
            paper_inference.use_route(resolve),
            patch("sigma.papers.login_activity.require_execution_access"),
            patch(
                "sigma.papers._paper_connection_at_dispatch",
                side_effect=AssertionError("legacy fallback"),
            ),
        ):
            review, model = await papers._provider_structured(
                {"evidence": "frozen evidence"},
                {},
                {},
                instructions="Review frozen evidence",
                schema_name="sigma_fixture_review",
                response_model=Answer,
                project_id="project",
            )
            self.assertEqual(model, OPENAI.model)
            usage = {}
            section, model = await papers._provider_structured(
                {"accepted_review": review.model_dump()},
                {},
                {"model": OPENAI.model, "reasoning_effort": OPENAI.effort},
                instructions="Write from accepted review",
                schema_name="sigma_fixture_write",
                response_model=Answer,
                project_id="project",
                usage_sink=usage,
            )
        self.assertEqual(section.model_dump(), {"result": "section accepted"})
        self.assertEqual(model, VERTEX.model)
        self.assertEqual(usage["output_tokens"], 40)
        old.before_dispatch.assert_awaited_once()
        new.before_dispatch.assert_awaited_once()
        old.finish.assert_awaited_once()
        new.finish.assert_awaited_once()
        self.assertEqual(old.finish.await_args.args[0], OPENAI)
        self.assertEqual(new.finish.await_args.args[0], VERTEX)
        self.assertIsNone(await paper_inference.route_for("project", None, "fixture"))

    async def test_read_only_selection_is_project_scoped(self):
        choice = paper_inference.PaperSelection(
            "project", "new", "vertex", VERTEX.model, VERTEX.effort
        )
        resolver = AsyncMock(return_value=choice)
        with paper_inference.use_selection(resolver):
            self.assertEqual(await paper_inference.selection_for("project", "/project"), choice)
            resolver.assert_awaited_once_with("project", "/project")
            with self.assertRaisesRegex(ProjectError, "selection unavailable"):
                await paper_inference.selection_for("other", "/other")
        self.assertIsNone(await paper_inference.selection_for("project", "/project"))

    async def test_installed_resolver_fails_closed(self):
        resolver = AsyncMock(side_effect=ProjectError("admission denied"))
        with (
            paper_inference.use_route(resolver),
            patch(
                "sigma.papers._paper_connection_at_dispatch",
                side_effect=AssertionError("legacy fallback"),
            ),
            self.assertRaisesRegex(ProjectError, "admission denied"),
        ):
            await papers._provider_structured(
                {},
                {},
                {},
                instructions="Review",
                schema_name="sigma_fixture_review",
                response_model=Answer,
                project_id="project",
            )


if __name__ == "__main__":
    unittest.main()
