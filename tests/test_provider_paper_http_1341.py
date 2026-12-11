"""Offline HTTP composition checks for paper task-owned registered admission."""

import unittest
from contextlib import asynccontextmanager
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI

from sigma import api, paper_eli5, paper_inference, paper_scores, papers, project_collaboration
from sigma.inference_adapter import Limits
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ExecutionBudget, ProviderRegistration


class RegisteredPaperHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_auxiliary_funding_is_lazy_and_uses_durable_identity(self):
        application = FastAPI()
        application.router.routes.extend(api.app.router.routes)
        browser = BrowserAuthority("owner", "generation", "synthetic-proof")
        registration = Mock(spec=ProviderRegistration)
        budget = ExecutionBudget(3, 1000, Decimal(1), "metered", Limits(5, 1000, 1000, 100))
        policy = AsyncMock(return_value=budget)
        selection = AsyncMock()
        selected = Mock(
            connection_id="connection", family="openai", model="model", effort="high"
        )
        resolver = AsyncMock()
        payload = {
            "path": "fixture.sigma",
            "expected_project_id": "project",
            "expected_binding": "connection",
        }
        identity = Mock(spec=paper_inference.PaperAuxiliaryIdentity)
        identity.kind = "score"
        identity.project_id = "project"
        identity.path = "fixture.sigma"
        identity.operation_id = "durable-score-operation"

        @asynccontextmanager
        async def funded(operation):
            self.assertIs(operation, identity)
            yield resolver

        registration.paper_auxiliary.return_value = paper_inference.PaperAuxiliaryAdmission(
            selection, funded
        )

        async def invoke(*args, **kwargs):
            auxiliary = kwargs["auxiliary"]
            current = await auxiliary.selection(identity.project_id, identity.path)
            self.assertEqual(
                current,
                paper_inference.PaperSelection("project", "connection", "openai", "model", "high"),
            )
            async with auxiliary.lifecycle(identity) as admitted:
                self.assertIs(admitted, resolver)
            return {"score": 80}

        with (
            patch.object(api, "_provider_execution_context", return_value=(registration, browser)),
            patch.object(api, "_registered_research_selection", return_value=selected),
            patch.object(api, "require_cloud_inference_binding") as legacy,
            patch.object(papers, "mark_scored_progress"),
            patch.object(project_collaboration, "note_artifact_author"),
            patch.object(paper_scores, "score_paper", return_value={"score": 80}) as score,
            patch.object(paper_eli5, "explain", return_value="cached") as explain,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as client:
                response = await client.post("/api/projects/papers/paper/score", json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                response = await client.post("/api/projects/papers/paper/eli5", json=payload)
                self.assertEqual(response.json(), {"markdown": "cached"})
                self.assertIsNotNone(explain.call_args.kwargs["auxiliary"])
                registration.paper_auxiliary.assert_not_called()
                score.side_effect = invoke
                application.state.registered_execution_budget_policy = policy
                response = await client.post("/api/projects/papers/paper/score", json=payload)
                self.assertEqual(response.status_code, 200, response.text)
                policy.assert_awaited_once_with(
                    browser, "project", "fixture.sigma", "score", "durable-score-operation"
                )
                registration.paper_auxiliary.assert_called_once_with(browser, budget)
                del application.state.registered_execution_budget_policy
                response = await client.post("/api/projects/papers/paper/score", json=payload)
                self.assertEqual(response.status_code, 503)
                response = await client.post("/api/projects/proposals/agentic", json=payload)
                self.assertEqual(response.status_code, 503)
            legacy.assert_not_called()


if __name__ == "__main__":
    unittest.main()
