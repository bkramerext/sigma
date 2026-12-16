"""Offline capability/proof foundation; no dispatch, credentials or network."""

import json
import unittest
from dataclasses import replace
from decimal import Decimal

from sigma.inference_adapter import (
    AttemptReceipt,
    InferenceBinding,
    InferenceObservation,
    openai_usage,
)
from sigma.model_catalog import EFFORTS
from sigma.projects import ProjectError
from sigma.provider_admission import _digest, _receipt_digest
from sigma.provider_model_test import LIMITS, MAX_TEST_COST, PROMPT
from sigma.provider_openai_model_test import completed_api_key_proof, prepare_api_key_test


def binding(**changes):
    original = InferenceBinding(
        "owner",
        "workspace:fixture",
        "operation",
        "attempt",
        "connection",
        "openai",
        "api_key",
        "api_key",
        "cloud_personal_api_key:fixture",
        None,
        None,
        "generation",
        "gpt-6-luna",
        "medium",
    )
    return replace(original, **changes)


def response():
    return {
        "status": "completed",
        "model": "gpt-6-luna",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "OK"}],
            }
        ],
        "usage": {
            "input_tokens": 20,
            "output_tokens": 4,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 2},
        },
    }


def observed(test, raw):
    wire = test.prepared.admission
    return InferenceObservation(
        wire.binding,
        "original-claim",
        wire.body_sha256,
        wire.body_bytes,
        AttemptReceipt("terminal", openai_usage(raw), 200),
        "completed",
        None,
    )


class OpenAIModelTestFoundation(unittest.TestCase):
    def test_fixed_wire_and_full_envelope(self):
        for effort in EFFORTS:
            for route in (
                binding(effort=effort),
                binding(
                    effort=effort,
                    kind="chatgpt_sponsored",
                    funding="sponsored",
                    openai_mode="api_key",
                ),
            ):
                with self.subTest(kind=route.kind, effort=effort):
                    test = prepare_api_key_test(route)
                    wire = test.prepared.admission
                    self.assertEqual(test.maximum_cost, Decimal("0.001792"))
                    self.assertLessEqual(test.maximum_cost, MAX_TEST_COST)
                    self.assertEqual(test.bounds.input_tokens, wire.body_bytes + 8192)
                    self.assertEqual(test.bounds.output_tokens, LIMITS.output_tokens)
                    self.assertEqual(
                        json.loads(wire.body),
                        {
                            "model": route.model,
                            "store": False,
                            "stream": False,
                            "input": [{"role": "user", "content": PROMPT}],
                            "reasoning": {"effort": effort},
                            "max_output_tokens": LIMITS.output_tokens,
                        },
                    )
                    self.assertFalse(test.prepared.personal_worker)
                    self.assertFalse(test.prepared.native_allowance)

    def test_unsupported_route_or_model(self):
        for route in (
            binding(model="gpt-6.1-sol"),
            binding(model="gpt-6-astra"),
            binding(model="unknown"),
            binding(effort="unknown"),
            binding(kind="chatgpt", funding="personal"),
            binding(kind="chatgpt_sponsored", funding="sponsored", openai_mode="chatgpt"),
            binding(kind="chatgpt_sponsored", funding="sponsored"),
            binding(
                family="vertex",
                kind="gemini",
                funding="google_project",
                model="gemini-3.5-flash",
                billing_project="fixture",
                location="global",
            ),
        ):
            with self.subTest(route=route), self.assertRaises(ProjectError):
                prepare_api_key_test(route)

    def test_candidate_proof_exact_receipt_no_response_body(self):
        test = prepare_api_key_test(binding())
        raw = response()
        observation = observed(test, raw)
        proof = completed_api_key_proof(test, raw, observation)
        self.assertEqual(
            proof,
            {
                "version": 2,
                "claim_id": observation.claim_id,
                "wire_sha": observation.request_sha256,
                "wire_bytes": observation.request_bytes,
                "binding_digest": _digest(observation.binding),
                "receipt_digest": _receipt_digest(observation.receipt),
                "terminal_reason": "completed",
                "exact_ok": True,
            },
        )

    def test_unknown_or_changed_observation_cannot_publish(self):
        test = prepare_api_key_test(binding())
        raw = response()
        original = observed(test, raw)
        receipt = original.receipt
        for observation in (
            replace(original, receipt=replace(receipt, state="unknown")),
            replace(original, receipt=replace(receipt, http_status=429)),
            replace(original, receipt=replace(receipt, observed_effective_mode="pro")),
            replace(original, terminal_reason="incomplete"),
            replace(original, request_sha256="wrong"),
            replace(original, request_bytes=original.request_bytes + 1),
            replace(original, binding=binding(authorization_generation="rotated")),
            replace(original, binding=binding(owner="other")),
            replace(original, claim_id=""),
        ):
            with self.subTest(observation=observation), self.assertRaises(ProjectError):
                completed_api_key_proof(test, raw, observation)
        # A replay of the unknown observation does not become success.
        unknown = replace(original, receipt=replace(receipt, state="unknown"))
        with self.assertRaises(ProjectError):
            completed_api_key_proof(test, raw, unknown)

    def test_wrong_or_unaccounted_response_cannot_publish(self):
        test = prepare_api_key_test(binding())
        variants = []
        for key, value in (
            ("status", "failed"),
            ("status", "incomplete"),
            ("model", "gpt-6.1-sol"),
            ("reasoning", {"mode": "pro"}),
            ("usage", {}),
        ):
            raw = response()
            raw[key] = value
            variants.append(raw)
        for usage_change in (
            {"input_tokens": test.bounds.input_tokens + 1},
            {"output_tokens": LIMITS.output_tokens + 1},
            {"input_tokens_details": {}},
            {"input_tokens_details": {"cached_tokens": 21}},
        ):
            raw = response()
            raw["usage"].update(usage_change)
            variants.append(raw)
        raw = response()
        raw["output"][0]["content"][0]["text"] = "OK!"
        variants.append(raw)
        raw = response()
        raw["output"][0]["content"].append({"type": "refusal", "refusal": "no"})
        variants.append(raw)
        raw = response()
        raw["output"].append({"type": "function_call"})
        variants.append(raw)
        for raw in variants:
            with self.subTest(raw=raw), self.assertRaises(ProjectError):
                completed_api_key_proof(test, raw, observed(test, raw))

    def test_tampered_prepared_wire_or_budget_denied(self):
        test = prepare_api_key_test(binding())
        raw = response()
        observation = observed(test, raw)
        wire = test.prepared.admission
        for changed in (
            replace(test, maximum_cost=Decimal("0.01")),
            replace(test, bounds=replace(test.bounds, input_tokens=1)),
            replace(
                test,
                prepared=replace(
                    test.prepared,
                    admission=replace(wire, body=b" " * (LIMITS.max_request_bytes + 1)),
                ),
            ),
        ):
            with self.subTest(changed=changed), self.assertRaises(ProjectError):
                completed_api_key_proof(changed, raw, observation)
