"""Actual portfolio scheduler with fresh routes and network-isolated mock transports."""

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import httpx2
from research_sessions_part1 import investigation, provider_response, setup, skeptic

from sigma import research_role_ingress as ingress
from sigma import research_role_scheduler as scheduler
from sigma import research_sessions as rs
from sigma.context_optimization import OptimizationConfig
from sigma.inference_adapter import CredentialLease, InferenceBinding, Limits, dispatch_openai
from sigma.inference_vertex import VertexCapability, dispatch_vertex_raw
from sigma.projects import ProjectError


class AdmittedScheduler(unittest.IsolatedAsyncioTestCase):
    async def _start_fixture(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        view, strategy, credential, config = await setup(Path(directory.name) / "fixture.sigma")
        path = view.path
        rs.save_limits(path, {**rs.DEFAULT_LIMITS, "research_rounds": 2, "model_calls": 4})
        real_save = rs._save

        def save_new_session(project_path, record):
            # Fixture-only server admission marker, set on initial save.
            record["inference_admission_version"] = ingress.VERSION
            real_save(project_path, record)

        async def defer_worker(*_args):
            return None

        with (
            patch.object(rs, "auth_context", new=AsyncMock(return_value=credential)),
            patch.object(rs, "configuration", new=AsyncMock(return_value=config)),
            patch.object(rs, "_worker", new=defer_worker),
            patch.object(rs, "_save", side_effect=save_new_session),
            patch.object(
                OptimizationConfig,
                "for_new_session",
                return_value=OptimizationConfig(),
            ),
        ):
            started = await rs.start_session(
                path, strategy.id, str(uuid4()), view.project.id, credential["identity"]
            )
            await asyncio.sleep(0)
        return path, started["id"]

    async def test_actual_scheduler_switches_and_commits_saved_roles(self):
        path, session_id = await self._start_fixture()
        routes = []
        authorities = []
        physical = []
        limits = Limits(30, 500_000, 1_000_000, 4000)

        async def resolve(identity):
            vertex = len(routes) == 1
            binding = InferenceBinding(
                owner="fixture-owner",
                project=identity.project_id,
                operation_id=identity.session_id,
                attempt_id=identity.attempt_id,
                connection_id=f"connection-{len(routes)}",
                family="vertex" if vertex else "openai",
                kind="gemini" if vertex else "api_key",
                funding="google_project" if vertex else "api_key",
                inference_principal=f"account-{len(routes)}",
                billing_project="fixture-project" if vertex else None,
                location="global" if vertex else None,
                authorization_generation=f"generation-{len(routes)}",
                model="gemini-3.5-flash" if vertex else "gpt-6.1-sol",
                effort="high",
            )
            authority = AsyncMock()
            authority.resolve.return_value = CredentialLease(
                binding,
                {"access_token": "fixture-vertex-opaque-4fa"}
                if vertex
                else {
                    "mode": "api_key",
                    "status": "connected",
                    "token": f"fixture-openai-opaque-{len(routes)}-43aa",
                },
            )
            if authorities:
                authorities[-1].resolve.side_effect = ProjectError("Old provider disconnected")
            authorities.append(authority)
            routes.append(identity)
            capability = (
                VertexCapability(
                    binding.connection_id,
                    binding.model,
                    "global",
                    "high",
                    "HIGH",
                    (binding.model,),
                    False,
                )
                if vertex
                else None
            )
            return ingress.ResearchRoleRoute(
                binding, authority, limits, vertex_capability=capability
            )

        async def openai_fixture(prepared, **kwargs):
            binding = prepared.admission.binding

            async def handler(request):
                payload = json.loads(request.content)
                identity = next(item for item in routes if item.attempt_id == binding.attempt_id)
                self.assertEqual(payload["model"], binding.model)
                physical.append(identity.attempt_id)
                output = (
                    investigation(identity.cycle)
                    if identity.role == "investigator"
                    else skeptic(identity.cycle)
                )
                return httpx.Response(
                    200, json={**provider_response(output), "model": binding.model}
                )

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        async def vertex_fixture(binding, **kwargs):
            async def handler(request):
                identity = next(item for item in routes if item.attempt_id == binding.attempt_id)
                self.assertEqual(identity.role, "skeptic")
                self.assertIn(investigation(1)["claim"], request.content.decode())
                physical.append(identity.attempt_id)
                return httpx2.Response(
                    200,
                    json={
                        "modelVersion": binding.model,
                        "responseId": "fixture-review",
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [{"text": json.dumps(skeptic(1))}],
                                },
                                "finishReason": "STOP",
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 120,
                            "candidatesTokenCount": 80,
                            "thoughtsTokenCount": 0,
                            "totalTokenCount": 200,
                        },
                    },
                )

            return await dispatch_vertex_raw(
                binding, **kwargs, transport=httpx2.MockTransport(handler)
            )

        with (
            patch.object(ingress, "dispatch_openai", side_effect=openai_fixture),
            patch.object(ingress, "dispatch_vertex_raw", side_effect=vertex_fixture),
            patch.object(rs, "auth_context", side_effect=ProjectError("Old provider unavailable")),
            patch.object(rs, "configuration", side_effect=ProjectError("Old model unavailable")),
        ):
            await scheduler.run_admitted_portfolio(path, session_id, resolve)
        finished = rs._read(path, session_id)
        self.assertEqual(len(finished["artifacts"]), 2, finished.get("message"))
        self.assertEqual(
            [step["role"] for step in finished["steps"]],
            ["investigator", "skeptic", "investigator", "skeptic"],
        )
        self.assertEqual(
            [step["provenance"]["provider"] for step in finished["steps"]],
            ["openai", "vertex", "openai", "openai"],
        )
        self.assertEqual(len(set(physical)), 4)
        self.assertEqual(finished["calls_used"], 4)
        for step, authority in zip(finished["steps"], authorities, strict=True):
            authority.resolve.assert_awaited_once()
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()
            self.assertEqual(
                step["inference_observation"]["claim_id"], authority.finish.await_args.args[2]
            )
            self.assertEqual(step["status"], "completed")
        self.assertIsNone(finished["estimated_cost_usd"])
        with self.assertRaisesRegex(ProjectError, "explicit attempt reconciliation"):
            await scheduler.run_admitted_portfolio(path, session_id, resolve)
        self.assertEqual(len(physical), 4)

    async def test_stop_cancels_claim_without_accepting_or_replaying(self):
        path, session_id = await self._start_fixture()
        authority = AsyncMock()
        sent = asyncio.Event()
        never = asyncio.Event()
        resolutions = []

        async def resolve(identity):
            resolutions.append(identity)
            binding = InferenceBinding(
                owner="fixture-owner",
                project=identity.project_id,
                operation_id=identity.session_id,
                attempt_id=identity.attempt_id,
                connection_id="fixture-connection",
                family="openai",
                kind="api_key",
                funding="api_key",
                inference_principal="fixture-account",
                billing_project=None,
                location=None,
                authorization_generation="fixture-generation",
                model="gpt-6.1-sol",
                effort="high",
            )
            authority.resolve.return_value = CredentialLease(
                binding,
                {"mode": "api_key", "status": "connected", "token": "fixture-stop-opaque-794"},
            )
            return ingress.ResearchRoleRoute(
                binding, authority, Limits(30, 500_000, 1_000_000, 4000)
            )

        async def fixture(prepared, **kwargs):
            async def handler(_request):
                sent.set()
                await never.wait()
                raise AssertionError("Cancelled transport must not complete")

            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        with (
            patch.object(ingress, "dispatch_openai", side_effect=fixture),
            patch.object(rs, "auth_context", side_effect=ProjectError("Old provider unavailable")),
        ):
            worker = asyncio.create_task(
                scheduler.run_admitted_portfolio(path, session_id, resolve)
            )
            try:
                await asyncio.wait_for(sent.wait(), timeout=10)
                with self.assertRaisesRegex(ProjectError, "already owns"):
                    await scheduler.run_admitted_portfolio(path, session_id, resolve)
                stopped = await rs.control_session(path, session_id, "stop")
                self.assertEqual(stopped["status"], "stopped")
                with self.assertRaises(asyncio.CancelledError):
                    await worker
                with self.assertRaisesRegex(ProjectError, "explicit attempt reconciliation"):
                    await scheduler.run_admitted_portfolio(path, session_id, resolve)
            finally:
                if not worker.done():
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

        record = rs._read(path, session_id)
        self.assertEqual(len(resolutions), 1)
        self.assertEqual(record["status"], "stopped")
        self.assertEqual(record["artifacts"], [])
        self.assertEqual(len(record["steps"]), 1)
        step = record["steps"][0]
        self.assertNotIn("output", step)
        self.assertEqual(step["status"], "interrupted")
        authority.before_dispatch.assert_awaited_once()
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "unknown")


if __name__ == "__main__":
    unittest.main()
