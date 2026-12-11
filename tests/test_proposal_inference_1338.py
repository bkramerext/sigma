"""Admitted proposal preview through the actual domain entrypoint."""

import hashlib
import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import httpx2

from sigma import proposals
from sigma.inference_adapter import CredentialLease, InferenceBinding, Limits, dispatch_openai
from sigma.inference_vertex import VertexCapability, dispatch_vertex_raw
from sigma.projects import ProjectError, create_strategy, initialize_project, inspect_project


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
                                "content": [{"type": "output_text", "text": json.dumps(candidate)}],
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
            with self.assertRaisesRegex(ProjectError, "own execution identity"):
                await proposals.generate_proposal(
                    view.path, request_id=request_id, infer_strategy=True, admitted_route=route
                )
            authority.before_dispatch.assert_awaited_once()

            vertex = replace(
                binding,
                attempt_id=str(uuid4()),
                operation_id=str(uuid4()),
                connection_id="vertex-connection",
                family="vertex",
                kind="gemini",
                funding="google_project",
                inference_principal="vertex-principal",
                billing_project="fixture-project",
                location="global",
                model="gemini-3.5-flash",
                effort="high",
            )
            vertex_authority = AsyncMock()
            vertex_authority.resolve.return_value = CredentialLease(
                vertex, {"access_token": "fixture-vertex-secret"}
            )
            capability = VertexCapability(
                vertex.connection_id, vertex.model, "global", "high", "HIGH", (vertex.model,), False
            )

            async def vertex_handler(request):
                payload = json.loads(request.content)
                self.assertIn("Test a research question", str(payload["contents"]))
                self.assertEqual(
                    vertex_authority.before_dispatch.await_args.args[0].body, request.content
                )
                self.assertNotIn("fixture-vertex-secret", request.content.decode())
                return httpx2.Response(
                    200,
                    json={
                        "responseId": "proposal-vertex",
                        "modelVersion": vertex.model,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": json.dumps(candidate)}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 50,
                            "totalTokenCount": 150,
                        },
                    },
                )

            async def vertex_adapter(binding, **kwargs):
                return await dispatch_vertex_raw(
                    binding, **kwargs, transport=httpx2.MockTransport(vertex_handler)
                )

            with (
                patch.object(proposals, "dispatch_vertex_raw", side_effect=vertex_adapter),
                patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
            ):
                result = await proposals.generate_proposal(
                    view.path,
                    request_id=vertex.operation_id,
                    admitted_route=proposals.AdmittedProposalRoute(
                        vertex, vertex_authority, route.limits, capability
                    ),
                )
            self.assertEqual(result["draft"], candidate)
            self.assertEqual(result["provenance"]["provider"], "vertex")
            provenance = proposals.accepted_provenance(result["receipt"], view.path)
            self.assertEqual(provenance.provider, "vertex")
            create_strategy(
                view.path,
                candidate["title"],
                candidate["approach"],
                candidate["summary"],
                provenance,
            )
            self.assertEqual(
                inspect_project(view.path).project.strategies[-1].provenance, provenance
            )
            vertex_authority.before_dispatch.assert_awaited_once()
            vertex_authority.finish.assert_awaited_once()

    async def test_admitted_mutation_commits_once_and_preserves_provider(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "project.sigma", "Inference project", "Find an approach"
            )
            path = view.path
            request_id = str(uuid4())
            action, reserved = proposals.begin_admitted_inference(
                path, view.project.id, request_id
            )
            self.assertEqual(action, "run")
            owner = reserved["owner"]
            binding = InferenceBinding(
                "owner",
                view.project.id,
                request_id,
                str(uuid4()),
                "connection",
                "vertex",
                "gemini",
                "google_project",
                "principal",
                "fixture-project",
                "global",
                "generation",
                "gemini-3.5-flash",
                "high",
            )
            authority = AsyncMock()
            authority.resolve.return_value = CredentialLease(
                binding, {"access_token": "fixture-vertex-secret"}
            )
            capability = VertexCapability(
                binding.connection_id, binding.model, "global", "high", "HIGH", (binding.model,), False
            )
            route = proposals.AdmittedProposalRoute(
                binding, authority, Limits(5, 200_000, 20_000, 1000), capability
            )
            candidate = {
                "title": "Test a construction",
                "summary": "Check a specific construction.",
                "approach": "Construct an example and compare its boundary conditions.",
            }

            async def claim(wire, _lease, _claim_id):
                from sigma.projects import project_read_lock

                with project_read_lock(path):
                    proposals.require_admitted_inference_intent(
                        path, request_id, owner, wire.binding
                    )
                    with self.assertRaisesRegex(ProjectError, "attempt identity changed"):
                        proposals.require_admitted_inference_intent(
                            path, request_id, owner, replace(wire.binding, attempt_id="other")
                        )

            authority.before_dispatch.side_effect = claim

            async def handler(request):
                self.assertEqual(
                    proposals.inference_status(path, view.project.id, request_id)["status"],
                    "dispatched",
                )
                return httpx2.Response(
                    200,
                    json={
                        "responseId": "mutation-vertex",
                        "modelVersion": binding.model,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": json.dumps(candidate)}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 100,
                            "candidatesTokenCount": 50,
                            "totalTokenCount": 150,
                        },
                    },
                )

            async def adapter(binding, **kwargs):
                return await dispatch_vertex_raw(
                    binding, **kwargs, transport=httpx2.MockTransport(handler)
                )

            with (
                patch.object(proposals, "dispatch_vertex_raw", side_effect=adapter),
                patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
            ):
                result = await proposals.generate_proposal(
                    path,
                    infer_strategy=True,
                    request_id=request_id,
                    inference_owner=owner,
                    admitted_route=route,
                )
                self.assertEqual(result["inference_status"], "completed")
                self.assertEqual(result["strategy"]["provenance"]["provider"], "vertex")
                self.assertEqual(result["strategy"]["provenance"]["inference_request_id"], request_id)
                action, replay = proposals.begin_admitted_inference(
                    path, view.project.id, request_id
                )
                self.assertEqual(action, "return")
                self.assertEqual(replay["strategy_id"], result["strategy"]["id"])
                with self.assertRaisesRegex(ProjectError, "reservation changed"):
                    await proposals.generate_proposal(
                        path,
                        infer_strategy=True,
                        request_id=request_id,
                        inference_owner=owner,
                        admitted_route=route,
                    )
            self.assertEqual(len(inspect_project(path).project.strategies), 1)
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()


    async def test_cross_process_cancel_prevents_late_candidate_acceptance(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "project.sigma", "Inference project", "Find an approach"
            )
            path = view.path
            request_id = str(uuid4())
            _, reserved = proposals.begin_admitted_inference(path, view.project.id, request_id)
            owner = reserved["owner"]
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
            }

            async def handler(request):
                # No registered local task: emulate cancellation by another process.
                await proposals.cancel_inference(path, view.project.id, request_id)
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "model": binding.model,
                        "output": [
                            {
                                "type": "message",
                                "content": [{"type": "output_text", "text": json.dumps(candidate)}],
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
            ):
                with self.assertRaisesRegex(ProjectError, "reservation changed or was cancelled"):
                    await proposals.generate_proposal(
                        path,
                        infer_strategy=True,
                        request_id=request_id,
                        inference_owner=owner,
                        admitted_route=route,
                    )
            self.assertFalse(inspect_project(path).project.strategies)
            action, record = proposals.begin_admitted_inference(path, view.project.id, request_id)
            self.assertEqual(action, "uncertain")
            self.assertEqual(record["status"], "uncertain")
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()

    async def test_cancel_after_candidate_checkpoint_blocks_recovery_commit(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "project.sigma", "Inference project", "Find an approach"
            )
            path = view.path
            request_id = str(uuid4())
            _, reserved = proposals.begin_admitted_inference(path, view.project.id, request_id)
            owner = reserved["owner"]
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
            candidate = {
                "title": "Test a construction",
                "summary": "Check a specific construction.",
                "approach": "Construct an example and compare its boundary conditions.",
            }
            proposals._mark_admitted_dispatched(path, request_id, owner, binding)
            _, context = proposals.suggestion_context_for(path, view)
            project = view.project
            record = proposals.record_inference_candidate(
                path,
                request_id,
                owner,
                candidate,
                binding.model,
                hashlib.sha256(context.encode()).hexdigest(),
                (),
                (
                    project.id,
                    project.title,
                    project.problem,
                    project.investigation_type,
                    project.ai_model,
                    project.reasoning_effort,
                    project.difficulty.value if project.difficulty else None,
                    project.show_advanced_outcome_details,
                ),
                provider=binding.family,
                provider_effort=binding.effort,
            )
            cancelled = await proposals.cancel_inference(path, project.id, request_id)
            self.assertEqual(cancelled["status"], "cancelled")
            with self.assertRaisesRegex(ProjectError, "reservation changed or was cancelled"):
                proposals.commit_inference_candidate(path, request_id, record)
            action, saved = proposals.begin_admitted_inference(path, project.id, request_id)
            self.assertEqual(action, "return")
            self.assertNotIn("candidate", saved)
            self.assertFalse(inspect_project(path).project.strategies)


if __name__ == "__main__":
    unittest.main()
