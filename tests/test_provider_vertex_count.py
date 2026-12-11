"""Offline exact count request and non-authoritative observation fixtures."""

import hashlib
import json
import unittest
from dataclasses import replace

from sigma.inference_adapter import InferenceBinding, WireAdmission
from sigma.provider_vertex_count import observe_count, prepare_count


class VertexCountTests(unittest.TestCase):
    def setUp(self):
        self.binding = InferenceBinding(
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

    def wire(self, **extra):
        body = json.dumps(
            {
                "contents": [{"role": "user", "parts": [{"text": "question"}]}],
                "systemInstruction": {"parts": [{"text": "instruction"}]},
                "generationConfig": {
                    "maxOutputTokens": 100,
                    "thinkingConfig": {"thinkingLevel": "HIGH"},
                    "responseMimeType": "application/json",
                    "responseJsonSchema": {"type": "object"},
                },
                **extra,
            }
        ).encode()
        return WireAdmission(
            self.binding, hashlib.sha256(body).hexdigest(), len(body), 100, body
        )

    def test_preserves_system_and_schema_and_observes_only(self):
        wire = self.wire()
        request = prepare_count(wire)
        self.assertEqual(request.body, wire.body)
        self.assertEqual(
            request.url,
            "https://aiplatform.googleapis.com/v1/projects/billing-project/locations/global"
            "/publishers/google/models/gemini-3.5-flash:countTokens",
        )
        result = observe_count(wire, request, status=200, response=b'{"totalTokens":42}')
        self.assertEqual(result.reported_tokens, 42)
        self.assertEqual(result.generation_sha256, wire.body_sha256)

    def test_rejects_unsupported_or_changed_request(self):
        with self.assertRaises(ValueError):
            prepare_count(self.wire(safetySettings=[]))
        wire = self.wire()
        request = prepare_count(wire)
        for changed in (
            replace(request, url="https://example.invalid"),
            replace(request, body=b"{}"),
            replace(request, generation_sha256="0" * 64),
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                observe_count(wire, changed, status=200, response=b'{"totalTokens":42}')

    def test_invalid_counts_are_not_accepted(self):
        wire = self.wire()
        request = prepare_count(wire)
        for response in (
            b'{"totalTokens":true}',
            b'{"totalTokens":0}',
            b'{"totalTokens":1048577}',
            b'{"totalTokens":42,"totalTokens":1}',
            b'{"error":{},"totalTokens":42}',
        ):
            with self.subTest(response=response), self.assertRaises(ValueError):
                observe_count(wire, request, status=200, response=response)
        with self.assertRaises(ValueError):
            observe_count(wire, request, status=429, response=b'{"totalTokens":42}')
