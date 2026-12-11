"""Network-isolated admitted chat integration through the actual respond entry."""

import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx
import httpx2

from sigma import chat
from sigma.inference_adapter import (
    CredentialLease,
    InferenceBinding,
    Limits,
    dispatch_openai,
)
from sigma.inference_vertex import VertexCapability, dispatch_vertex
from sigma.projects import ProjectError


class AdmittedChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_admitted_supervisor_uses_exact_pair_and_validated_receipt(self):
        binding = InferenceBinding(
            "owner",
            "project",
            "session",
            "supervisor-attempt",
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
            binding, {"mode": "api_key", "status": "connected", "token": "fixture-only-token"}
        )
        route = chat.AdmittedChatRoute(binding, authority, Limits(5, 100_000, 10_000, 500))
        assessment = {
            "assessment": "Independent review",
            "dimensions": {
                "objective_alignment": 6,
                "originality": 5,
                "substantive_advancement": 5,
                "evidence_validation": 4,
                "research_health": 7,
            },
            "action": "continue",
            "recipient": None,
            "guidance": "",
            "breakthrough_candidate": False,
            "breakthrough_detail": "",
        }

        async def handler(request):
            payload = json.loads(request.content)
            self.assertIn("Frozen objective", payload["input"][0]["content"])
            self.assertIn("Investigator finding", payload["input"][0]["content"])
            self.assertIn("Skeptic objection", payload["input"][0]["content"])
            self.assertIn("Review the process", payload["input"][0]["content"])
            self.assertEqual(payload["max_output_tokens"], 500)
            self.assertEqual(
                payload["instructions"],
                chat.session_supervisor.INSTRUCTIONS
                + chat.session_supervisor.SAFE_GUIDANCE_INSTRUCTIONS,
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
                                    "text": json.dumps(assessment),
                                }
                            ],
                        }
                    ],
                    "usage": {"input_tokens": 100, "output_tokens": 20},
                },
            )

        async def adapter(prepared, **kwargs):
            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        observed = []

        async def review(attempt_id):
            return await chat.respond_admitted_supervisor(
                route=route,
                project_id="project",
                session_id="session",
                attempt_id=attempt_id,
                messages=[
                    {"speaker": "ai_1", "text": "Investigator finding"},
                    {"speaker": "ai_2", "text": "Skeptic objection"},
                ],
                research_objective="Frozen objective",
                repeated_text="Review the process",
                process_guidance_codes=True,
                on_observation=observed.append,
            )

        with (
            patch.object(chat, "dispatch_openai", side_effect=adapter),
            patch.object(chat, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(
                chat.cloud_research,
                "start_provider_attempt",
                side_effect=AssertionError("Legacy billing"),
            ),
        ):
            with self.assertRaisesRegex(ProjectError, "execution identity"):
                await review("wrong-attempt")
            authority.before_dispatch.assert_not_awaited()
            result = await review(binding.attempt_id)
        self.assertEqual(
            result.assessment, chat.session_supervisor.parse_assessment(json.dumps(assessment))
        )
        self.assertEqual(result.observation.binding, binding)
        self.assertEqual(result.observation.receipt.state, "terminal")
        self.assertEqual(observed, [result.observation])
        authority.before_dispatch.assert_awaited_once()
        authority.finish.assert_awaited_once()

    async def test_actual_chat_uses_bound_route_not_legacy_credentials(self):
        binding = InferenceBinding(
            "owner",
            "project",
            "conversation",
            "attempt",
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
            binding, {"mode": "api_key", "status": "connected", "token": "fixture-only-token"}
        )
        route = chat.AdmittedChatRoute(binding, authority, Limits(5, 100_000, 10_000, 200))

        async def handler(request):
            payload = json.loads(request.content)
            self.assertEqual(payload["max_output_tokens"], 200)
            transcript = payload["input"][0]["content"]
            self.assertIn("Human:\nQuestion", transcript)
            self.assertIn("AI #2:\nPrior response", transcript)
            self.assertNotIn("Private assessment", transcript)
            self.assertNotIn("fixture-only-token", request.content.decode())
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": binding.model,
                    "output": [
                        {"type": "message", "content": [{"type": "output_text", "text": "Reply"}]}
                    ],
                    "usage": {"input_tokens": 100, "output_tokens": 5},
                },
            )

        async def adapter(prepared, **kwargs):
            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        with (
            patch.object(chat, "dispatch_openai", side_effect=adapter),
            patch.object(chat, "auth_context", side_effect=AssertionError("Legacy auth")),
            patch.object(chat, "models", side_effect=AssertionError("Legacy discovery")),
            patch.object(
                chat.cloud_research,
                "start_provider_attempt",
                side_effect=AssertionError("Legacy billing"),
            ),
        ):
            result = await chat.respond(
                speaker="ai_1",
                messages=[
                    {"speaker": "human", "text": "Question"},
                    {"speaker": "ai_2", "text": "Prior response"},
                    {"speaker": "supervisor", "text": "Private assessment"},
                ],
                conversation_id="conversation",
                model=binding.model,
                reasoning_effort=binding.effort,
                admitted_route=route,
            )
        self.assertEqual(result, "Reply")
        authority.before_dispatch.assert_awaited_once()
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "terminal")

        with self.assertRaisesRegex(ProjectError, "execution identity"):
            await chat.respond(
                speaker="ai_1",
                messages=[{"speaker": "human", "text": "Question"}],
                conversation_id="different",
                model=binding.model,
                reasoning_effort=binding.effort,
                admitted_route=route,
            )
        authority.before_dispatch.assert_awaited_once()

    async def test_vertex_chat_reconstructs_semantic_transcript(self):
        binding = InferenceBinding(
            "owner",
            "project",
            "conversation",
            "attempt-vertex",
            "vertex-connection",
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
            supports_text=True,
        )
        route = chat.AdmittedChatRoute(
            binding, authority, Limits(5, 100_000, 10_000, 200), capability
        )

        async def handler(request):
            body = json.loads(request.content)
            self.assertIn("Earlier OpenAI response", str(body["contents"]))
            self.assertIn(chat.INSTRUCTIONS["ai_2"], str(body["systemInstruction"]))
            self.assertNotIn("fixture-vertex-secret", request.content.decode())
            return httpx2.Response(
                200,
                json={
                    "modelVersion": binding.model,
                    "responseId": "fixture-chat",
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": "Vertex reply"}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 50,
                        "candidatesTokenCount": 5,
                        "thoughtsTokenCount": 0,
                        "totalTokenCount": 55,
                    },
                },
            )

        async def adapter(binding, **kwargs):
            return await dispatch_vertex(binding, **kwargs, transport=httpx2.MockTransport(handler))

        with (
            patch.object(chat, "dispatch_vertex", side_effect=adapter),
            patch.object(chat, "auth_context", side_effect=AssertionError("Legacy auth")),
        ):
            result = await chat.respond(
                speaker="ai_2",
                messages=[
                    {"speaker": "human", "text": "Question"},
                    {"speaker": "ai_1", "text": "Earlier OpenAI response"},
                ],
                conversation_id="conversation",
                model=binding.model,
                reasoning_effort=binding.effort,
                admitted_route=route,
            )
        self.assertEqual(result, "Vertex reply")
        authority.before_dispatch.assert_awaited_once()
        authority.finish.assert_awaited_once()
        self.assertEqual(authority.finish.await_args.args[1].state, "terminal")


if __name__ == "__main__":
    unittest.main()
