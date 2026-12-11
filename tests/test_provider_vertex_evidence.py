"""Offline evidence contract; not evidence of actual Google entitlement."""

import hashlib
import json
import unittest
from dataclasses import replace

from sigma.inference_adapter import InferenceBinding, WireAdmission
from sigma.provider_vertex_evidence import (
    VertexEntitlement,
    VertexInputCount,
    evidenced_vertex_bounds,
)


class VertexEvidenceTests(unittest.TestCase):
    def setUp(self):
        binding = InferenceBinding(
            "owner",
            "sigma-project",
            "operation",
            "attempt",
            "connection",
            "vertex",
            "gemini",
            "google_project",
            "account",
            "billing-project",
            "global",
            "generation",
            "gemini-3.5-flash",
            "high",
        )
        body = json.dumps(
            {
                "contents": [{"role": "user", "parts": [{"text": "fixture"}]}],
                "systemInstruction": {"parts": [{"text": "system"}]},
                "generationConfig": {
                    "maxOutputTokens": 100,
                    "thinkingConfig": {"thinkingLevel": "HIGH"},
                    "responseMimeType": "application/json",
                    "responseJsonSchema": {"type": "object"},
                },
            }
        ).encode()
        digest = hashlib.sha256(body).hexdigest()
        self.wire = WireAdmission(binding, digest, len(body), 100, body)
        self.entitlement = VertexEntitlement(binding, 1000, 1100)
        self.count = VertexInputCount(binding, digest, 100, 42, 1001, 1100)

    def test_exact_count_and_conservative_fallback(self):
        self.assertEqual(
            evidenced_vertex_bounds(self.wire, self.entitlement, now=1010).input_tokens,
            1_048_576,
        )
        exact = evidenced_vertex_bounds(
            self.wire, self.entitlement, now=1010, count=self.count
        )
        self.assertEqual(exact.input_tokens, 42)
        self.assertEqual(exact.output_tokens, 100)

    def test_entitlement_is_bound_and_fresh(self):
        for changed in (
            replace(self.entitlement, expires_at=1010),
            replace(self.entitlement, observed_at=1011),
            replace(self.entitlement, expires_at=2000),
            replace(
                self.entitlement,
                binding=replace(self.wire.binding, authorization_generation="changed"),
            ),
            replace(
                self.entitlement,
                binding=replace(self.wire.binding, billing_project="other"),
            ),
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                evidenced_vertex_bounds(self.wire, changed, now=1010, count=self.count)

    def test_count_cannot_transfer_or_mismatch_wire(self):
        for changed in (
            replace(self.count, body_sha256="0" * 64),
            replace(self.count, output_limit=101),
            replace(self.count, input_tokens=True),
            replace(self.count, input_tokens=0),
            replace(self.count, input_tokens=1_048_577),
            replace(self.count, expires_at=1010),
            replace(self.count, binding=replace(self.wire.binding, attempt_id="other")),
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                evidenced_vertex_bounds(self.wire, self.entitlement, now=1010, count=changed)

    def test_wire_digest_is_independently_validated(self):
        changed = replace(self.wire, body=self.wire.body + b" ")
        with self.assertRaises(ValueError):
            evidenced_vertex_bounds(changed, self.entitlement, now=1010, count=self.count)
