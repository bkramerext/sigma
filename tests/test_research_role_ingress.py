"""Offline persistent B2 research role checkpoints and physical-attempt ingress."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from research_sessions_part1 import investigation, provider_response, skeptic

from sigma import research_role_ingress as ingress
from sigma import research_sessions as rs
from sigma.inference_adapter import CredentialLease, InferenceBinding, Limits, dispatch_openai
from sigma.projects import ProjectError, initialize_project


class PersistentRoleIngress(unittest.IsolatedAsyncioTestCase):
    async def test_saved_roles_use_fresh_attempt_routes(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        view = initialize_project(
            Path(directory.name) / "research.json", "Saved research", "A bounded question"
        )
        operation = str(uuid4())
        record = {
            "id": operation,
            "project_id": view.project.id,
            "project_path": view.path,
            "session_number": 1,
            "status": "running",
            "inference_admission_version": 1,
            # Historical settings are not credentials or routing authority.
            "model": "retired-provider-model",
            "reasoning_effort": "low",
            "mode": "chatgpt",
            "steps": [],
        }
        first = InferenceBinding(
            owner="owner",
            project=view.project.id,
            operation_id=operation,
            attempt_id=str(uuid4()),
            connection_id="first-connection",
            family="openai",
            kind="api_key",
            funding="api_key",
            inference_principal="first-account",
            billing_project=None,
            location=None,
            authorization_generation="generation-one",
            model="gpt-6.1-sol",
            effort="high",
        )
        second = replace(
            first,
            attempt_id=str(uuid4()),
            connection_id="second-connection",
            inference_principal="second-account",
            authorization_generation="generation-two",
            model="gpt-6-luna",
        )
        limits = Limits(20, 500_000, 1_000_000, 1000)
        context = {"objective": "A bounded question"}
        authorities = [AsyncMock(), AsyncMock()]
        wires = []

        def add_step(binding, role, supplied):
            step = {
                "id": binding.attempt_id,
                "role": role,
                "status": "running",
                "inference_admission_version": 1,
                "semantic_checkpoint": ingress.semantic_checkpoint(record, role, supplied),
            }
            record["steps"].append(step)
            rs._save(view.path, record)
            return step

        async def dispatch_with_fixture(prepared, *, limits, authority):
            binding = prepared.admission.binding

            async def handler(request):
                payload = json.loads(request.content)
                self.assertEqual(payload["model"], binding.model)
                self.assertEqual(payload["max_output_tokens"], 1000)
                self.assertEqual(request.content, prepared.admission.body)
                self.assertNotIn("retired-provider-model", request.content.decode())
                self.assertNotIn(first.connection_id, request.content.decode())
                wires.append(payload)
                output = investigation(1) if binding == first else skeptic(1)
                if binding == second:
                    self.assertIn(investigation(1)["claim"], payload["input"])
                response = {**provider_response(output), "model": binding.model}
                if binding == second:
                    response["usage"]["input_tokens_details"] = {"cached_tokens": 999_999}
                return httpx.Response(200, json=response)

            return await dispatch_openai(
                prepared, limits=limits, authority=authority, transport=httpx.MockTransport(handler)
            )

        for binding, authority in zip((first, second), authorities, strict=True):
            authority.resolve.return_value = CredentialLease(
                binding,
                {
                    "mode": "api_key",
                    "status": "connected",
                    "token": "fixture-credential-6b52e841c5d9",
                },
            )
        with (
            patch.object(ingress, "dispatch_openai", side_effect=dispatch_with_fixture),
            patch.object(
                rs, "auth_context", side_effect=ProjectError("Old account unavailable")
            ) as old,
        ):
            one = add_step(first, "investigator", context)
            result = await ingress.dispatch_saved_role(
                view.path,
                "investigator",
                context,
                ingress.ResearchRoleRoute(first, authorities[0], limits),
            )
            self.assertEqual(result.output["claim"], investigation(1)["claim"])
            self.assertEqual(result.provenance["model"], first.model)
            self.assertEqual(result.usage_status, "measured")
            self.assertFalse(result.usage.invalid)
            self.assertEqual(result.usage, authorities[0].finish.await_args.args[1].usage)
            self.assertEqual(
                result.wire_sha256, authorities[0].before_dispatch.await_args.args[0].body_sha256
            )
            self.assertEqual(rs._read(view.path, operation)["steps"][0], one)
            one.update(status="completed", output=result.output, provenance=result.provenance)
            rs._save(view.path, record)
            authorities[0].resolve.side_effect = ProjectError("First connection disconnected")
            saved = rs._read(view.path, operation)["steps"][0]["output"]
            review_context = {"objective": "A bounded question", "investigator_output": saved}
            add_step(second, "skeptic", review_context)
            reviewed = await ingress.dispatch_saved_role(
                view.path,
                "skeptic",
                review_context,
                ingress.ResearchRoleRoute(second, authorities[1], limits),
            )
            self.assertEqual(reviewed.output["response"], skeptic(1)["response"])
            self.assertEqual(reviewed.provenance["model"], second.model)
            self.assertEqual(reviewed.usage_status, "invalid")
            self.assertTrue(reviewed.usage.invalid)
            self.assertEqual(reviewed.usage, authorities[1].finish.await_args.args[1].usage)
            with self.assertRaisesRegex(ProjectError, "checkpoint changed"):
                await ingress.dispatch_saved_role(
                    view.path,
                    "skeptic",
                    {"objective": "Changed"},
                    ingress.ResearchRoleRoute(second, authorities[1], limits),
                )
            with self.assertRaisesRegex(ProjectError, "another project"):
                await ingress.dispatch_saved_role(
                    view.path,
                    "skeptic",
                    review_context,
                    ingress.ResearchRoleRoute(
                        replace(second, project="foreign"), authorities[1], limits
                    ),
                )
            # Non-pattern credential material must not be copied into the
            # checkpoint or reach the claim/transport, including JSON escapes.
            secret = 'opaque"fixture'
            third = replace(second, attempt_id=str(uuid4()))
            denied = AsyncMock()
            denied.resolve.return_value = CredentialLease(
                third, {"mode": "api_key", "status": "connected", "token": secret}
            )
            unsafe = {"objective": f"Echo {secret} in research"}
            checkpoint = add_step(third, "investigator", unsafe)["semantic_checkpoint"]
            self.assertNotIn("opaque", json.dumps(checkpoint))
            with self.assertRaisesRegex(ProjectError, "contains credential material"):
                await ingress.dispatch_saved_role(
                    view.path,
                    "investigator",
                    unsafe,
                    ingress.ResearchRoleRoute(third, denied, limits),
                )
            denied.resolve.assert_awaited_once()
            denied.before_dispatch.assert_not_awaited()
            denied.finish.assert_not_awaited()
            old.assert_not_called()
        self.assertEqual(len(wires), 2)
        for binding, authority in zip((first, second), authorities, strict=True):
            authority.resolve.assert_awaited_once()
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()
            actual, receipt, claim = authority.finish.await_args.args
            self.assertEqual(actual, binding)
            self.assertEqual(receipt.state, "terminal")
            self.assertEqual(claim, authority.before_dispatch.await_args.args[2])
        self.assertEqual(rs._read(view.path, operation)["steps"][0]["output"], saved)


if __name__ == "__main__":
    unittest.main()
