"""Offline signature and exact scope tests for bounded Personal evidence."""

import hashlib
import hmac
import unittest
from dataclasses import replace

from sigma.inference_adapter import InferenceBinding
from sigma.provider_personal_evidence import (
    PersonalBoundObservation,
    SignedPersonalObservation,
    VerifiedPersonalBoundSource,
)
from sigma.provider_routing import CatalogScope


class PersonalEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.key = b"fixture-only-verifier-key-material" * 2
        self.now = 1000
        self.binding = InferenceBinding(
            "owner",
            "project",
            "run",
            "attempt",
            "connection",
            "openai",
            "chatgpt",
            "personal",
            "cloud_personal_chatgpt:workspace:account",
            None,
            None,
            "generation",
            "gpt-6.1-sol",
            "high",
        )
        self.scope = CatalogScope(
            "owner",
            "connection",
            "openai",
            self.binding.inference_principal,
            None,
            None,
            "generation",
            "openai-reviewed-2026-10-23",
        )
        self.observation = PersonalBoundObservation(
            "owner",
            "project",
            "connection",
            self.binding.inference_principal,
            "generation",
            "gpt-6.1-sol",
            "high",
            50,
            990,
            1100,
            "fixture-observation",
            "bounded_direct_subscription_generation",
        )

    def signed(self, observation):
        signature = hmac.new(self.key, observation.canonical(), hashlib.sha256).hexdigest()
        return SignedPersonalObservation(observation, signature)

    def source(self, *observations):
        return VerifiedPersonalBoundSource(
            verifier_key=self.key, observations=observations, clock=lambda: self.now
        )

    def test_exact_scope_cap_and_no_worker_or_sponsor_substitution(self):
        source = self.source(self.signed(self.observation))
        self.assertTrue(source.verifies_scope(self.scope))
        self.assertTrue(source.verifies_scope(self.scope, "project", "gpt-6.1-sol", "high"))
        self.assertTrue(source(self.binding, 50))
        self.assertFalse(source(self.binding, 51))
        self.assertFalse(source(self.binding, True))
        for field in (
            "owner",
            "project",
            "connection_id",
            "inference_principal",
            "authorization_generation",
            "model",
            "effort",
        ):
            self.assertFalse(source(replace(self.binding, **{field: "different"}), 50))
        self.assertFalse(source.verifies_scope(self.scope, "different"))
        self.assertFalse(source.verifies_scope(self.scope, "project", "different", "high"))
        self.assertFalse(
            source.verifies_scope(replace(self.scope, authorization_generation="rotated"))
        )
        self.assertFalse(
            source.verifies_scope(
                replace(self.scope, inference_principal="cloud_personal_worker:workspace:account")
            )
        )
        self.assertFalse(
            source(replace(self.binding, kind="chatgpt_sponsored", funding="sponsored"), 50)
        )
        self.now = 1100
        self.assertFalse(source(self.binding, 50))
        self.assertFalse(source.verifies_scope(self.scope))

    def test_reject_forgery_ambiguity_and_non_bound_observation(self):
        signed = self.signed(self.observation)
        for source in (
            self.source(),
            self.source(signed, signed),
            self.source(replace(signed, signature="0" * 64)),
            self.source(
                replace(signed, observation=replace(self.observation, maximum_output_tokens=100))
            ),
            self.source(self.signed(replace(self.observation, verification="catalog_access"))),
            self.source(self.signed(replace(self.observation, expires_at=1400))),
            self.source(self.signed(replace(self.observation, observed_at=1001))),
            self.source(self.signed(replace(self.observation, maximum_output_tokens=True))),
        ):
            self.assertFalse(source(self.binding, 50))
            self.assertFalse(source.verifies_scope(self.scope))
        with self.assertRaises(ValueError):
            VerifiedPersonalBoundSource(verifier_key=b"short", observations=())


if __name__ == "__main__":
    unittest.main()
