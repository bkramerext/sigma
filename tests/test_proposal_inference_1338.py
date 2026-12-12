"""Admitted proposal preview through the actual domain entrypoint."""

import asyncio
import hashlib
import json
import unittest
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import httpx2

from sigma import proposals, strategy_inference_ingress
from sigma.inference_adapter import CredentialLease, InferenceBinding, Limits, dispatch_openai
from sigma.inference_vertex import VertexCapability, dispatch_vertex_raw
from sigma.projects import ProjectError, create_strategy, initialize_project, inspect_project


class AdmittedProposalTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_cancellation_is_project_and_owner_scoped(self):
        with TemporaryDirectory() as directory:
            first = initialize_project(
                Path(directory) / "first.sigma", "First project", "Find an approach"
            )
            second = initialize_project(
                Path(directory) / "second.sigma", "Second project", "Find another approach"
            )
            request_id = str(uuid4())
            first_entered = asyncio.Event()
            second_entered = asyncio.Event()

            async def unexpected_route() -> proposals.AdmittedProposalRoute:
                raise AssertionError("Cancelled lifecycle unexpectedly resumed")

            @asynccontextmanager
            async def lifecycle(
                path, _project, _operation, _owner
            ) -> AsyncIterator[proposals.AdmittedProposalRoute]:
                entered = first_entered if path == first.path else second_entered
                entered.set()
                await asyncio.Event().wait()
                yield await unexpected_route()

            first_task = asyncio.create_task(
                proposals.run_admitted_strategy_inference(
                    first.path, first.project.id, request_id, lifecycle
                )
            )
            second_task = None
            try:
                await asyncio.wait_for(first_entered.wait(), timeout=5)
                missing = await proposals.cancel_admitted_inference(
                    second.path, second.project.id, request_id
                )
                self.assertEqual(missing, {"status": "not_found"})
                self.assertFalse(first_task.done())
                self.assertNotIn(proposals._request_key(request_id), proposals._cancelled_requests)
                second_task = asyncio.create_task(
                    proposals.run_admitted_strategy_inference(
                        second.path, second.project.id, request_id, lifecycle
                    )
                )
                await asyncio.wait_for(second_entered.wait(), timeout=5)
                with self.assertRaisesRegex(ProjectError, "already being processed"):
                    await proposals.run_admitted_strategy_inference(
                        first.path, first.project.id, request_id, lifecycle
                    )
                stopped = await proposals.cancel_admitted_inference(
                    second.path, second.project.id, request_id
                )
                self.assertEqual(stopped["status"], "cancelled")
                with self.assertRaises(asyncio.CancelledError):
                    await second_task
                self.assertFalse(first_task.done())
                self.assertEqual(
                    proposals.inference_status(first.path, first.project.id, request_id)["status"],
                    "reserved",
                )
                await proposals.cancel_admitted_inference(first.path, first.project.id, request_id)
                with self.assertRaises(asyncio.CancelledError):
                    await first_task
            finally:
                tasks = [first_task] if second_task is None else [first_task, second_task]
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def test_registered_cancellation_never_adopts_legacy_request(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "project.sigma", "Inference project", "Find an approach"
            )
            request_id = str(uuid4())
            task = asyncio.create_task(asyncio.Event().wait())
            proposals.register_request(request_id, task)
            try:
                missing = await proposals.cancel_admitted_inference(
                    view.path, view.project.id, request_id
                )
                self.assertEqual(missing, {"status": "not_found"})
                self.assertFalse(task.done())
                proposals.begin_inference(
                    view.path, view.project.id, request_id, "legacy-account", "api_key"
                )
                with self.assertRaisesRegex(ProjectError, "cancellation identity changed"):
                    await proposals.cancel_admitted_inference(
                        view.path, view.project.id, request_id
                    )
                self.assertFalse(task.done())
                self.assertEqual(
                    proposals.inference_status(view.path, view.project.id, request_id)["status"],
                    "reserved",
                )
                legacy = await proposals.cancel_inference(view.path, view.project.id, request_id)
                self.assertEqual(legacy["status"], "cancelled")
                self.assertTrue(task.cancelled())
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                proposals.unregister_request(request_id, task)

    async def test_logical_mutation_lifecycle_skips_terminal_replay(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "project.sigma", "Inference project", "Find an approach"
            )
            path = view.path
            request_id = str(uuid4())
            events = []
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

            @asynccontextmanager
            async def lifecycle(project_path, project_id, operation, owner):
                self.assertEqual(
                    (project_path, project_id, operation), (path, view.project.id, request_id)
                )
                events.append("enter")

                async def claim(wire, lease, claim_id):
                    with proposals.project_write_lock(path, advance_revision=False):
                        proposals.require_admitted_inference_intent(
                            path, request_id, owner, wire.binding
                        )

                authority.before_dispatch.side_effect = claim
                try:
                    yield proposals.AdmittedProposalRoute(
                        binding, authority, Limits(5, 200_000, 20_000, 1000)
                    )
                finally:
                    events.append("exit")

            async def handler(request):
                events.append("wire")
                payload = json.loads(request.content)
                expected = proposals._proposal_payload(
                    {"model": binding.model, "reasoning_effort": binding.effort},
                    payload["input"],
                    infer_strategy=True,
                    suggestion_only=False,
                )
                expected["max_output_tokens"] = 1000
                self.assertEqual(
                    request.content,
                    httpx.Request("POST", str(request.url), json=expected).content,
                )
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "model": binding.model,
                        "output": [
                            {
                                "type": "message",
                                "content": [
                                    {
                                        "type": "output_text",
                                        "text": json.dumps(
                                            {
                                                "title": "Test a construction",
                                                "summary": "Check a specific construction.",
                                                "approach": "Compare the boundary conditions.",
                                            }
                                        ),
                                    }
                                ],
                            }
                        ],
                        "usage": {"input_tokens": 100, "output_tokens": 10},
                    },
                )

            async def adapter(prepared, **kwargs):
                return await dispatch_openai(
                    prepared, **kwargs, transport=httpx.MockTransport(handler)
                )

            with (
                patch.object(
                    strategy_inference_ingress, "dispatch_proposal_openai", side_effect=adapter
                ),
                patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
            ):
                accepted = await proposals.run_admitted_strategy_inference(
                    path, view.project.id, request_id, lifecycle
                )
                replay = await proposals.run_admitted_strategy_inference(
                    path, view.project.id, request_id, lifecycle
                )
            self.assertEqual(accepted["inference_status"], "completed")
            self.assertEqual(replay["strategy"]["id"], accepted["strategy"]["id"])
            self.assertEqual(events, ["enter", "wire", "exit"])
            self.assertEqual(len(inspect_project(path).project.strategies), 1)
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()

    async def test_logical_mutation_in_progress_and_uncertain_skip_lifecycle(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "project.sigma", "Inference project", "Find an approach"
            )
            path = view.path
            request_id = str(uuid4())
            entered = asyncio.Event()

            async def unexpected_route() -> proposals.AdmittedProposalRoute:
                raise AssertionError("Blocked lifecycle unexpectedly resumed")

            @asynccontextmanager
            async def lifecycle(
                _path, _project, _operation, _owner
            ) -> AsyncIterator[proposals.AdmittedProposalRoute]:
                entered.set()
                await asyncio.Event().wait()
                yield await unexpected_route()

            def forbidden(*_args):
                raise AssertionError("Replay opened another provider lifecycle")

            task = asyncio.create_task(
                proposals.run_admitted_strategy_inference(
                    path, view.project.id, request_id, lifecycle
                )
            )
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                with self.assertRaisesRegex(ProjectError, "already being processed"):
                    await proposals.run_admitted_strategy_inference(
                        path, view.project.id, request_id, forbidden
                    )
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

            uncertain_id = str(uuid4())
            _, reserved = proposals.begin_admitted_inference(path, view.project.id, uncertain_id)
            binding = InferenceBinding(
                "owner",
                view.project.id,
                uncertain_id,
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
            proposals._mark_admitted_dispatched(path, uncertain_id, reserved["owner"], binding)
            proposals.fail_inference(path, uncertain_id, reserved["owner"], uncertain=True)
            with self.assertRaisesRegex(ProjectError, "already have reached"):
                await proposals.run_admitted_strategy_inference(
                    path, view.project.id, uncertain_id, forbidden
                )
            self.assertFalse(inspect_project(path).project.strategies)

    async def test_logical_mutation_stop_during_lifecycle_never_dispatches(self):
        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "project.sigma", "Inference project", "Find an approach"
            )
            path = view.path
            request_id = str(uuid4())
            entered = asyncio.Event()
            exited = asyncio.Event()

            async def unexpected_route() -> proposals.AdmittedProposalRoute:
                raise AssertionError("Cancelled lifecycle unexpectedly resumed")

            @asynccontextmanager
            async def lifecycle(
                _path, _project, _operation, _owner
            ) -> AsyncIterator[proposals.AdmittedProposalRoute]:
                try:
                    entered.set()
                    await asyncio.Event().wait()
                    yield await unexpected_route()
                finally:
                    exited.set()

            with patch.object(
                strategy_inference_ingress, "dispatch_proposal_openai", new_callable=AsyncMock
            ) as dispatch:
                task = asyncio.create_task(
                    proposals.run_admitted_strategy_inference(
                        path, view.project.id, request_id, lifecycle
                    )
                )
                await asyncio.wait_for(entered.wait(), timeout=5)
                cancelled = await proposals.cancel_inference(path, view.project.id, request_id)
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertTrue(exited.is_set())
                self.assertEqual(cancelled["status"], "cancelled")
                replay = await proposals.run_admitted_strategy_inference(
                    path, view.project.id, request_id, lifecycle
                )
                self.assertEqual(replay["status"], "cancelled")
                dispatch.assert_not_awaited()
            self.assertFalse(inspect_project(path).project.strategies)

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
                patch.object(
                    strategy_inference_ingress, "dispatch_proposal_openai", side_effect=adapter
                ),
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
                patch.object(
                    strategy_inference_ingress, "dispatch_vertex_raw", side_effect=vertex_adapter
                ),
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
            action, reserved = proposals.begin_admitted_inference(path, view.project.id, request_id)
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
                binding.connection_id,
                binding.model,
                "global",
                "high",
                "HIGH",
                (binding.model,),
                False,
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
                patch.object(
                    strategy_inference_ingress, "dispatch_vertex_raw", side_effect=adapter
                ),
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
                self.assertEqual(
                    result["strategy"]["provenance"]["inference_request_id"], request_id
                )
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
                patch.object(
                    strategy_inference_ingress, "dispatch_proposal_openai", side_effect=adapter
                ),
                patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
                self.assertRaisesRegex(ProjectError, "reservation changed or was cancelled"),
            ):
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

    async def test_admitted_no_strategy_is_terminal_and_never_redispatched(self):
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
            calls = 0

            async def handler(request):
                nonlocal calls
                calls += 1
                self.assertEqual(
                    proposals.inference_status(path, view.project.id, request_id)["status"],
                    "dispatched",
                )
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "model": binding.model,
                        "output": [
                            {
                                "type": "message",
                                "content": [
                                    {
                                        "type": "output_text",
                                        "text": json.dumps(
                                            {"title": "", "summary": "", "approach": ""}
                                        ),
                                    }
                                ],
                            }
                        ],
                        "usage": {"input_tokens": 100, "output_tokens": 10},
                    },
                )

            async def adapter(prepared, **kwargs):
                return await dispatch_openai(
                    prepared, **kwargs, transport=httpx.MockTransport(handler)
                )

            with (
                patch.object(
                    strategy_inference_ingress, "dispatch_proposal_openai", side_effect=adapter
                ),
                patch.object(proposals, "auth_context", side_effect=AssertionError("Legacy auth")),
            ):
                result = await proposals.generate_proposal(
                    path,
                    infer_strategy=True,
                    request_id=request_id,
                    inference_owner=owner,
                    admitted_route=route,
                )
                self.assertEqual(result["inference_status"], "no_strategy")
                self.assertIsNone(result["strategy"])
                action, saved = proposals.begin_admitted_inference(
                    path, view.project.id, request_id
                )
                self.assertEqual(action, "return")
                self.assertEqual(saved["status"], "no_strategy")
                self.assertNotIn("candidate", saved)
                with self.assertRaisesRegex(ProjectError, "reservation changed"):
                    await proposals.generate_proposal(
                        path,
                        infer_strategy=True,
                        request_id=request_id,
                        inference_owner=owner,
                        admitted_route=route,
                    )
            self.assertEqual(calls, 1)
            self.assertFalse(inspect_project(path).project.strategies)
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()

    async def test_shared_admitted_status_poll_does_not_advance_project_revision(self):
        from sigma import cloud_auth, cloud_workspaces
        from sigma import project_collaboration as shared

        with TemporaryDirectory() as directory:
            root = Path(directory)
            view = initialize_project(
                root / "project.sigma", "Inference project", "Find an approach"
            )
            path = view.path
            request_id = str(uuid4())
            principal = cloud_auth.Principal(
                subject="fixture-shared-owner", email="owner@example.org", role="member"
            )
            workspace = cloud_workspaces.Workspace(
                workspace_id="owner-workspace",
                subject_hash="owner-hash",
                path=root,
                email=principal.email,
                verified_subject=principal.subject,
            )

            def revision():
                with shared._db() as db:
                    return db.execute(
                        "SELECT revision FROM shared_projects WHERE path=?", (path,)
                    ).fetchone()[0]

            with (
                patch.object(cloud_workspaces, "storage_root", return_value=root),
                patch.object(cloud_workspaces, "current", return_value=workspace),
                patch.object(cloud_auth, "current_principal", return_value=principal),
            ):
                shared.register_owner(inspect_project(path))
                with shared._db() as db:
                    db.execute(
                        "INSERT INTO shared_collaborators(path,email) VALUES (?,?)",
                        (path, "collaborator@example.org"),
                    )
                lease = shared.acquire_lease(path, "Research session")
                self.assertIsNotNone(lease)
                try:
                    with shared.bind_lease(path, lease):
                        initial = revision()
                        action, _ = proposals.begin_admitted_inference(
                            path, view.project.id, request_id
                        )
                        self.assertEqual(action, "run")
                        for _ in range(2):
                            status = proposals.inference_status(path, view.project.id, request_id)
                            self.assertEqual(status["status"], "reserved")
                            self.assertEqual(revision(), initial)
                        cancelled = await proposals.cancel_inference(
                            path, view.project.id, request_id
                        )
                        self.assertEqual(cancelled["status"], "cancelled")
                        self.assertEqual(revision(), initial)
                        create_strategy(path, "New direction", "Test a construction", "Summary")
                        self.assertGreater(revision(), initial)
                finally:
                    shared.release_lease(path, lease)

    async def test_cancel_before_admitted_dispatch_never_resolves_provider(self):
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
            route = proposals.AdmittedProposalRoute(
                binding, authority, Limits(5, 200_000, 20_000, 1000)
            )
            cancelled = await proposals.cancel_inference(path, view.project.id, request_id)
            self.assertEqual(cancelled["status"], "cancelled")
            with (
                patch.object(
                    strategy_inference_ingress, "dispatch_proposal_openai", new_callable=AsyncMock
                ) as dispatch,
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
                dispatch.assert_not_awaited()
            authority.resolve.assert_not_awaited()
            authority.before_dispatch.assert_not_awaited()
            authority.finish.assert_not_awaited()
            action, record = proposals.begin_admitted_inference(path, view.project.id, request_id)
            self.assertEqual(action, "return")
            self.assertEqual(record["status"], "cancelled")
            self.assertFalse(inspect_project(path).project.strategies)

    async def test_logical_mutation_recovers_candidate_without_lifecycle(self):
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
            proposals.record_inference_candidate(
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

            def forbidden(*_args):
                raise AssertionError("Recovery opened another provider lifecycle")

            result = await proposals.run_admitted_strategy_inference(
                path, project.id, request_id, forbidden
            )
            self.assertEqual(result["inference_status"], "completed")
            self.assertEqual(result["strategy"]["provenance"]["provider"], "openai")
            replay = await proposals.run_admitted_strategy_inference(
                path, project.id, request_id, forbidden
            )
            self.assertEqual(replay["strategy"]["id"], result["strategy"]["id"])
            self.assertEqual(len(inspect_project(path).project.strategies), 1)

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
