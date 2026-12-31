"""Offline persistent B2 research role checkpoints and physical-attempt ingress."""

import json
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import httpx
import httpx2
from research_sessions_part1 import investigation, provider_response, skeptic

from sigma import research_role_ingress as ingress
from sigma import research_sessions as rs
from sigma.inference_adapter import (
    CredentialLease,
    IncompleteInference,
    InferenceBinding,
    Limits,
    dispatch_openai,
)
from sigma.inference_vertex import VertexCapability, dispatch_vertex_raw
from sigma.projects import ProjectError, initialize_project
from sigma.provider_vertex_json import VertexDomainJSON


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
            family="vertex",
            kind="gemini",
            funding="google_project",
            billing_project="synthetic-project",
            location="global",
            model="gemini-3.5-flash",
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

        async def dispatch_with_fixture(prepared, *, limits, authority, on_observation):
            binding = prepared.admission.binding

            async def handler(request):
                payload = json.loads(request.content)
                self.assertEqual(payload["model"], binding.model)
                self.assertEqual(payload["max_output_tokens"], 1000)
                self.assertEqual(request.content, prepared.admission.body)
                self.assertNotIn("retired-provider-model", request.content.decode())
                self.assertNotIn(first.connection_id, request.content.decode())
                wires.append(payload)
                self.assertEqual(binding, first)
                output = investigation(1)
                response = {**provider_response(output), "model": binding.model}
                return httpx.Response(200, json=response)

            return await dispatch_openai(
                prepared,
                limits=limits,
                authority=authority,
                transport=httpx.MockTransport(handler),
                on_observation=on_observation,
            )

        capability = VertexCapability(
            second.connection_id, second.model, "global", "high", "HIGH", (second.model,), False
        )
        vertex_finish = "STOP"
        invalid_role_output = False

        async def vertex_fixture(binding, **kwargs):
            async def handler(request):
                payload = json.loads(request.content)
                self.assertNotIn(first.connection_id, request.content.decode())
                self.assertIn(investigation(1)["claim"], request.content.decode())
                self.assertEqual(
                    payload["generationConfig"]["responseMimeType"], "application/json"
                )
                config = payload["generationConfig"]
                # Exercise the real full Skeptic contract through the SDK.
                # A provider grammar-size rejection cannot occur because the
                # exact admitted JSON-mode request has no native schema.
                self.assertNotIn("responseSchema", config)
                self.assertNotIn("responseJsonSchema", config)
                semantic = rs._role_request_payload(
                    rs._read(view.path, operation), "skeptic", review_context, semantic_only=True
                )
                self.assertTrue(
                    VertexDomainJSON(semantic["text"]["format"]["schema"]).matches_wire(
                        payload, semantic["input"], semantic["instructions"]
                    )
                )
                wires.append(payload)
                return httpx2.Response(
                    200,
                    json={
                        "responseId": "fixture-response",
                        "modelVersion": binding.model,
                        "candidates": [
                            {
                                "content": {
                                    "role": "model",
                                    "parts": [
                                        {
                                            "text": json.dumps(
                                                {"response": "invalid"}
                                                if invalid_role_output
                                                else skeptic(1)
                                            )
                                        }
                                    ],
                                },
                                "finishReason": vertex_finish,
                            }
                        ],
                        "usageMetadata": {
                            "promptTokenCount": 120,
                            "candidatesTokenCount": 80,
                            "thoughtsTokenCount": 0,
                            "totalTokenCount": 200,
                            "cachedContentTokenCount": 999_999,
                        },
                    },
                )

            self.assertEqual(kwargs["json_schema"], rs._role_wire_schema("skeptic", review_context))
            return await dispatch_vertex_raw(
                binding, **kwargs, transport=httpx2.MockTransport(handler)
            )

        authorities[0].resolve.return_value = CredentialLease(
            first,
            {"mode": "api_key", "status": "connected", "token": "fixture-openai-opaque-93d7"},
        )
        authorities[1].resolve.return_value = CredentialLease(
            second, {"access_token": "fixture-vertex-opaque-a96f"}
        )
        with (
            patch.object(ingress, "dispatch_openai", side_effect=dispatch_with_fixture),
            patch.object(ingress, "dispatch_vertex_raw", side_effect=vertex_fixture),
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
                ingress.ResearchRoleRoute(
                    second, authorities[1], limits, vertex_capability=capability
                ),
            )
            self.assertEqual(reviewed.output["response"], skeptic(1)["response"])
            self.assertEqual(reviewed.provenance["model"], second.model)
            self.assertEqual(reviewed.usage_status, "invalid")
            self.assertTrue(reviewed.usage.invalid)
            self.assertEqual(reviewed.usage, authorities[1].finish.await_args.args[1].usage)
            self.assertIsNone(reviewed.transcript_accepted_response_digest)
            self.assertEqual(
                reviewed.observation.claim_id, authorities[1].finish.await_args.args[2]
            )
            with self.assertRaisesRegex(ProjectError, "checkpoint changed"):
                await ingress.dispatch_saved_role(
                    view.path,
                    "skeptic",
                    {"objective": "Changed"},
                    ingress.ResearchRoleRoute(
                        second, authorities[1], limits, vertex_capability=capability
                    ),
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
            third = replace(first, attempt_id=str(uuid4()))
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
            # An SDK preparation failure after a valid lease is not an
            # account-sign-in failure or an admitted physical attempt.
            preparing = replace(second, attempt_id=str(uuid4()))
            preparing_authority = AsyncMock()
            preparing_authority.resolve.return_value = CredentialLease(
                preparing, {"access_token": "fixture-vertex-preparation-token"}
            )
            preparing_step = add_step(preparing, "skeptic", review_context)
            diagnostics = ingress.RoleAttemptDiagnostics()
            with (
                patch(
                    "sigma.inference_vertex.model_request",
                    side_effect=ProjectError("Synthetic SDK preparation failure"),
                ),
                self.assertRaises(ProjectError),
            ):
                await ingress.dispatch_saved_role(
                    view.path,
                    "skeptic",
                    review_context,
                    ingress.ResearchRoleRoute(
                        preparing, preparing_authority, limits, vertex_capability=capability
                    ),
                    diagnostics=diagnostics,
                )
            self.assertEqual(diagnostics.phase, "provider_preparation")
            preparing_authority.resolve.assert_awaited_once()
            preparing_authority.before_dispatch.assert_not_awaited()
            preparing_authority.finish.assert_not_awaited()
            self.assertEqual(rs._read(view.path, operation)["steps"][-1], preparing_step)
            # A proven partial terminal is settled but cannot become output.
            partial = replace(second, attempt_id=str(uuid4()))
            partial_authority = AsyncMock()
            partial_authority.resolve.return_value = CredentialLease(
                partial, {"access_token": "fixture-vertex-opaque-b17c"}
            )
            vertex_finish = "MAX_TOKENS"
            partial_step = add_step(partial, "skeptic", review_context)
            observed = []
            with self.assertRaises(IncompleteInference):
                await ingress.dispatch_saved_role(
                    view.path,
                    "skeptic",
                    review_context,
                    ingress.ResearchRoleRoute(
                        partial, partial_authority, limits, vertex_capability=capability
                    ),
                    on_observation=observed.append,
                )
            partial_authority.finish.assert_awaited_once()
            self.assertEqual(len(observed), 1)
            self.assertEqual(observed[0].binding, partial)
            self.assertEqual(observed[0].receipt.state, "terminal")
            self.assertEqual(observed[0].claim_id, partial_authority.finish.await_args.args[2])
            self.assertEqual(rs._read(view.path, operation)["steps"][-1], partial_step)
            # JSON mode does not weaken the domain gate: valid JSON with
            # missing role fields must settle once and remain unaccepted.
            invalid = replace(second, attempt_id=str(uuid4()))
            invalid_authority = AsyncMock()
            invalid_authority.resolve.return_value = CredentialLease(
                invalid, {"access_token": "fixture-vertex-opaque-invalid"}
            )
            vertex_finish = "STOP"
            invalid_role_output = True
            invalid_step = add_step(invalid, "skeptic", review_context)
            with self.assertRaises(ProjectError):
                await ingress.dispatch_saved_role(
                    view.path,
                    "skeptic",
                    review_context,
                    ingress.ResearchRoleRoute(
                        invalid, invalid_authority, limits, vertex_capability=capability
                    ),
                )
            invalid_authority.before_dispatch.assert_awaited_once()
            invalid_authority.finish.assert_awaited_once()
            self.assertEqual(invalid_authority.finish.await_args.args[1].state, "terminal")
            self.assertEqual(rs._read(view.path, operation)["steps"][-1], invalid_step)
            old.assert_not_called()
        self.assertEqual(len(wires), 4)
        for binding, authority in zip((first, second), authorities, strict=True):
            authority.resolve.assert_awaited_once()
            authority.before_dispatch.assert_awaited_once()
            authority.finish.assert_awaited_once()
            actual, receipt, claim = authority.finish.await_args.args
            self.assertEqual(actual, binding)
            self.assertEqual(receipt.state, "terminal")
            self.assertEqual(claim, authority.before_dispatch.await_args.args[2])
        self.assertEqual(rs._read(view.path, operation)["steps"][0]["output"], saved)

    def test_gateway_admitted_evidence_keeps_requested_alias_separate_from_served_candidate(self):
        import hashlib

        from sigma.research_admitted_evidence import FIELD, VERSION, accepted_evidence, observe_wire

        attempt_id = str(uuid4())
        alias = "fixture/auto"
        served = "vendor-b/model"
        effort = "medium"
        served_effort = "high"
        context = {"objective": "A bounded question"}
        instructions = "Investigate the stated question."
        semantic = {
            "input": json.dumps(context, ensure_ascii=False, separators=(",", ":")),
            "instructions": instructions,
            "text": {"format": {"name": "research_investigator"}},
        }
        body = json.dumps(
            {
                "model": alias,
                "reasoning": {"effort": effort},
                "instructions": instructions,
                "input": semantic["input"],
                "stream": True,
                "store": False,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode()
        projection = observe_wire(body, "gateway", semantic, attempt_id)
        semantic_sha = hashlib.sha256(
            json.dumps(semantic, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()
        claim_id = str(uuid4())
        receipt = {
            "claim_id": claim_id,
            "attempt_id": attempt_id,
            "provider": "gateway",
            "model": alias,
            "reasoning_effort": effort,
            "receipt_state": "terminal",
            "request_sha256": projection["wire_sha256"],
            "observed_served_model": served,
            "observed_served_effort": served_effort,
            "usage": {
                "input_tokens": 10,
                "output_tokens": 4,
                "cached_input_tokens": 2,
                "reasoning_output_tokens": 1,
                "cache_write_input_tokens": 3,
                "invalid": False,
            },
        }
        provenance = {
            "attempt_id": attempt_id,
            "provider": "gateway",
            "requested_model": alias,
            "model": served,
            "reasoning_effort": served_effort,
        }
        step = {
            "id": attempt_id,
            "role": "investigator",
            "status": "completed",
            "inference_admission_version": VERSION,
            "reasoning_effort": effort,
            "token_usage_status": "reported",
            "semantic_checkpoint": {
                "role": "investigator",
                "version": VERSION,
                "sha256": semantic_sha,
            },
            FIELD: projection,
            "inference_observation": receipt,
            "provenance": provenance,
        }
        self.assertEqual(accepted_evidence(step), projection)
        mismatched = {**step, "provenance": {**provenance, "requested_model": served}}
        self.assertIsNone(accepted_evidence(mismatched))


class AdmittedCompiler(unittest.IsolatedAsyncioTestCase):
    async def test_compiler_requires_settlement_and_does_not_replay(self):
        for proof, late_failure in ((True, False), (False, False), (True, True)):
            with self.subTest(proof=proof, late_failure=late_failure):
                await self._exercise_compiler(proof, late_failure)

    def test_gateway_auxiliary_settlement_matches_receipt_served_candidate(self):
        from dataclasses import asdict

        from sigma.inference_adapter import UsageObservation
        from sigma.provider_research_auxiliary import ResearchAuxiliaryIntent
        from sigma.provider_settlement_proof import ResearchSettlementProof
        from sigma.research_admitted_compiler import registered_auxiliary_settled

        attempt_id = uuid4().hex
        claim_id = str(uuid4())
        wire_sha256 = "a" * 64
        usage = UsageObservation(10, 4, 2, 1, False, 3)
        proof = ResearchSettlementProof(
            attempt_id,
            claim_id,
            wire_sha256,
            "receipt-digest",
            "gateway",
            "fixture/auto",
            "medium",
            "api_key",
            usage,
            100,
            reserved_liability_units=200,
            observed_served_model="vendor-b/model",
            observed_served_effort="high",
        )
        jobs = Mock()
        jobs.auxiliary_settlement.return_value = proof
        intent = ResearchAuxiliaryIntent(
            path="/fixture/project.json",
            project_id="project",
            session_id="session",
            task_id="fixture-task",
            attempt_id=attempt_id,
            purpose="reference_compiler",
            context_sha256="a" * 64,
        )
        observation = {
            "attempt_id": attempt_id,
            "claim_id": claim_id,
            "wire_sha256": wire_sha256,
            "provider": "gateway",
            "model": "fixture/auto",
            "reasoning_effort": "medium",
            "receipt_state": "terminal",
            "observed_served_model": "vendor-b/model",
            "observed_served_effort": "high",
            "usage": asdict(usage),
        }
        self.assertTrue(registered_auxiliary_settled(jobs, intent, observation))
        jobs.auxiliary_settlement.assert_called_once_with(
            intent,
            claim_id=claim_id,
            wire_sha256=wire_sha256,
            family="gateway",
            model="fixture/auto",
            effort="medium",
        )
        self.assertFalse(
            registered_auxiliary_settled(
                jobs, intent, {**observation, "observed_served_effort": "medium"}
            )
        )

    async def _exercise_compiler(self, proof, late_failure):
        from contextlib import asynccontextmanager

        from sigma import research_admitted_compiler as service
        from sigma import research_reference_compiler as compiler

        with TemporaryDirectory() as directory:
            view = initialize_project(
                Path(directory) / "compiler.json", "Compiler fixture", "Bounded question"
            )
            session_id = str(uuid4())
            frozen = {"sources": [{"id": "method", "title": "Method"}], "sha256": "fixture"}
            record = {
                "id": session_id,
                "session_number": 1,
                "project_id": view.project.id,
                "project_path": view.path,
                "status": "queued",
                "inference_admission_version": ingress.VERSION,
                "research_method_sources": frozen,
                "reference_compilation": {
                    "version": compiler.VERSION,
                    "status": "pending",
                    "source_sha256": frozen["sha256"],
                    "attempts": [],
                },
                "steps": [],
            }
            rs._save(view.path, record)
            authority = AsyncMock()
            sends = []

            @asynccontextmanager
            async def route(intent, *, verify_checkpoint):
                verify_checkpoint()
                binding = InferenceBinding(
                    owner="owner",
                    project=view.project.id,
                    operation_id=session_id,
                    attempt_id=intent.attempt_id,
                    connection_id="fixture",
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
                    {"mode": "api_key", "status": "connected", "token": "fixture-secret-value"},
                )

                async def claim(wire, lease, claim_id):
                    verify_checkpoint()
                    sends.append(wire.body_sha256)

                authority.before_dispatch.side_effect = claim
                yield ingress.ResearchRoleRoute(
                    binding, authority, Limits(20, 500_000, 1_000_000, 1000)
                )

            async def adapter(prepared, **kwargs):
                async def handler(request):
                    self.assertEqual(request.content, prepared.admission.body)
                    value = {
                        "guidance": "Check boundary conditions.",
                        "selected_source_ids": ["method"],
                        "omitted_source_ids": [],
                        "rationale": "Relevant.",
                    }
                    return httpx.Response(
                        200,
                        json={
                            **provider_response(value),
                            "model": prepared.admission.binding.model,
                        },
                    )

                return await dispatch_openai(
                    prepared, **kwargs, transport=httpx.MockTransport(handler)
                )

            def settled(intent, observation):
                self.assertEqual(intent.attempt_id, observation["attempt_id"])
                self.assertEqual(sends, [observation["wire_sha256"]])
                self.assertEqual(observation["receipt_state"], "terminal")
                return proof

            validate = compiler.validate_result
            validations = 0

            def validate_result(raw, sources):
                nonlocal validations
                validations += 1
                if late_failure and validations == 2:
                    raise ProjectError("Fixture rejects full-source validation")
                return validate(raw, sources)

            accepted = proof and not late_failure

            with (
                patch.object(compiler, "validate_result", side_effect=validate_result),
                patch.object(rs, "methodology_digest", return_value="fixture"),
                patch.object(rs, "retrieval_readiness_errors", return_value=[]),
                patch("sigma.research_auxiliary_ingress.dispatch_openai", side_effect=adapter),
                patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
            ):
                result = await service.ensure_admitted_compilation(
                    view.path, session_id, route=route, settled=settled
                )
                self.assertEqual(result, accepted)
                saved = rs._read(view.path, session_id)
                stage = saved["reference_compilation"]
                self.assertEqual(stage["status"], "completed" if accepted else "interrupted")
                self.assertEqual(len(stage["attempts"]), 1)
                self.assertEqual(
                    stage["attempts"][0]["usage_status"], "known" if proof else "unknown"
                )
                self.assertEqual("guidance" in stage, accepted)
                self.assertEqual(saved["steps"], [])
                self.assertEqual(
                    await service.ensure_admitted_compilation(
                        view.path, session_id, route=route, settled=settled
                    ),
                    accepted,
                )
                if accepted:
                    proof = False
                    with self.assertRaisesRegex(ProjectError, "proof changed"):
                        await service.ensure_admitted_compilation(
                            view.path, session_id, route=route, settled=settled
                        )
                authority.before_dispatch.assert_awaited_once()
                authority.finish.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
