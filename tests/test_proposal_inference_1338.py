"""Admitted proposal preview through the actual domain entrypoint."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from sigma import proposals
from sigma.inference_adapter import CredentialLease, InferenceBinding, Limits, dispatch_openai
from sigma.projects import ProjectError, initialize_project


class AdmittedProposalTests(unittest.IsolatedAsyncioTestCase):
    async def test_admitted_preview_and_signed_provider_receipt(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "project.sigma", "Proposal project", "Test a research question"
            )
            request_id = str(uuid4())
            binding = InferenceBinding(
                "owner",
                view.project.id,
                request_id,
                str(uuid4()),
                "connection",
                "openai",
                "api_key",
                "api_key",
                "principal",
                None,
                None,
                "generation",
                "gpt-6.1-sol",
                "low",
            )
            authority = AsyncMock()
            authority.resolve.return_value = CredentialLease(
                binding, {"mode": "api_key", "status": "connected", "token": "fixture-secret"}
            )
            route = proposals.AdmittedProposalRoute(
                binding, authority, Limits(5, 200_000, 20_000, 1000)
            )
            candidate = {
                "title": "Test a construction",
                "summary": "Check a specific construction.",
                "approach": "Construct an example and compare its boundary conditions.",
                "first_tests": "Test the smallest example.",
                "assumptions": "The construction can be defined.",
                "failure_modes": "A boundary case fails.",
            }

            async def handler(request):
                payload = json.loads(request.content)
                self.assertEqual(payload["max_output_tokens"], 1000)
                self.assertEqual(payload["model"], binding.model)
                self.assertNotIn("fixture-secret", request.content.decode())
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "model": binding.model,
                        "output": [
                            {
                                "type": "message",
                                "content": [
                                    {"type": "output_text", "text": json.dumps(candidate)}
                                ],
                            }
                        ],
                        "usage": {"input_tokens": 100, "output_tokens": 50},
                    },
                )

            async def adapter(prepared, **kwargs):
                return await dispatch_openai(
                    prepared, **kwargs, transport=httpx.MockTransport(handler)
                )

            with (
                patch.object(proposals, "dispatch_openai", side_effect=adapter),
                patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
                patch.object(
                    proposals, "configuration", side_effect=AssertionError("Legacy discovery")
                ),
            ):
                result = await proposals.generate_proposal(
                    view.path, request_id=request_id, admitted_route=route
                )
            self.assertEqual(result["draft"], candidate)
            self.assertEqual(result["provenance"]["provider"], "openai")
            self.assertEqual(
                proposals.accepted_provenance(result["receipt"], view.path).provider, "openai"
            )
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()
            with self.assertRaisesRegex(ProjectError, "nonmutating execution identity"):
                await proposals.generate_proposal(
                    view.path, request_id=request_id, infer_strategy=True, admitted_route=route
                )
            authority.before_dispatch.assert_awaited_once()

            receipt = proposals._receipt(
                view.project.id, "gemini-3.5-flash", "high", provider="vertex"
            )
            self.assertEqual(proposals.accepted_provenance(receipt, view.path).provider, "vertex")


if __name__ == "__main__":
    unittest.main()
