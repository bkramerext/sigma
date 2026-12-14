"""Offline handoff fixtures; no production entitlement is established."""

import hashlib
import json
import unittest
from dataclasses import replace

from sigma.inference_adapter import CredentialLease, InferenceBinding, WireAdmission
from sigma.provider_vertex_evidence import VertexEntitlement
from sigma.provider_vertex_preflight import prepare_vertex_evidence, prepare_vertex_grant


class VertexPreflightTests(unittest.IsolatedAsyncioTestCase):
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
                "generationConfig": {
                    "maxOutputTokens": 100,
                    "thinkingConfig": {"thinkingLevel": "HIGH"},
                },
            }
        ).encode()
        self.wire = WireAdmission(binding, hashlib.sha256(body).hexdigest(), len(body), 100, body)
        self.lease = CredentialLease(binding, {"access_token": "fixture", "expires_at": 1100})
        self.now = 1000

    async def source(self, wire, lease):
        self.assertEqual(wire, self.wire)
        self.assertEqual(lease, self.lease)
        return VertexEntitlement(wire.binding, self.now, self.now + 90)

    async def prepare(self, source):
        return await prepare_vertex_evidence(
            self.wire, self.lease, source=source, clock=lambda: self.now
        )

    async def test_missing_source_denies(self):
        with self.assertRaisesRegex(ValueError, "No reviewed Vertex entitlement source"):
            await self.prepare(None)

    async def test_exact_wire_and_full_capacity(self):
        prepared = await self.prepare(self.source)
        self.assertEqual(prepared.bounds(self.wire, now=1001).input_tokens, 1_048_576)
        changed = replace(self.wire, binding=replace(self.wire.binding, attempt_id="changed"))
        with self.assertRaises(ValueError):
            prepared.bounds(changed, now=1001)
        with self.assertRaises(ValueError):
            prepared.bounds(self.wire, now=1090)

    async def test_only_new_ordinary_grants_opt_into_upper_estimate(self):
        legacy = (await self.prepare(self.source)).bounds(self.wire, now=1001)
        prepared = prepare_vertex_grant(self.wire, self.lease, now=self.now)
        ordinary = prepared.bounds(self.wire, now=1001)
        assert legacy.tariff is not None and ordinary.tariff is not None
        self.assertEqual(
            ordinary.tariff,
            replace(legacy.tariff, revision=legacy.tariff.revision + ":cache-unknown-upper-v1"),
        )
        self.assertEqual(ordinary.input_tokens, legacy.input_tokens)
        self.assertEqual(ordinary.output_tokens, legacy.output_tokens)
        with self.assertRaises(ValueError):
            prepared.bounds(self.wire, now=1100)

    async def test_mismatched_source_and_expiry_during_await(self):
        async def wrong(wire, lease):
            binding = replace(wire.binding, authorization_generation="other")
            return VertexEntitlement(binding, self.now, self.now + 90)

        with self.assertRaises(ValueError):
            await self.prepare(wrong)

        async def slow(wire, lease):
            self.now = 1100
            return VertexEntitlement(wire.binding, self.now, self.now + 90)

        with self.assertRaises(ValueError):
            await self.prepare(slow)
