"""Offline explicit policy and registration trust-boundary checks."""

import hashlib
import hmac
import json
import os
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

from sigma import projects
from sigma.inference_adapter import CredentialLease, InferenceBinding, Limits, WireAdmission
from sigma.provider_inventory import DiscoveredConnection, auto_dispatch_authorized
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_release_policy import (
    ExecutionGrant,
    ExplicitBudgetPolicy,
    SignedVertexObservation,
    VerifiedVertexGrantSource,
    VertexGrantObservation,
    prepare_release_components,
    require_explicit_quota_configuration,
)
from sigma.provider_routing import CatalogScope, ConnectionOption
from sigma.provider_vertex_preflight import prepare_vertex_evidence


class ReleasePolicyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.browser = BrowserAuthority("owner", "epoch", "proof")
        self.budget = ExecutionBudget(
            4, 3000000, Decimal("0.25"), "metered", Limits(10, 4096, 4096, 100)
        )
        self.grant = ExecutionGrant("owner", "project", "p.sigma", "research", self.budget)
        self.binding = InferenceBinding(
            "owner",
            "project",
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
        self.observation = VertexGrantObservation(
            "owner",
            "project",
            "connection",
            "account",
            "billing-project",
            "global",
            "generation",
            "gemini-3.5-flash",
            "high",
            1000,
            1100,
            "fixture",
            "successful_generation",
        )
        self.key = b"fixture-only-verifier-key-00000000"
        self.now = 1001

    def signed(self, observation):
        return SignedVertexObservation(
            observation, hmac.new(self.key, observation.canonical(), hashlib.sha256).hexdigest()
        )

    def source(self, *observations):
        return VerifiedVertexGrantSource(
            verifier_key=self.key, observations=observations, clock=lambda: self.now
        )

    def wire(self, binding):
        body = json.dumps(
            {
                "contents": [{"role": "user", "parts": [{"text": "fixture"}]}],
                "generationConfig": {
                    "maxOutputTokens": 100,
                    "thinkingConfig": {"thinkingLevel": "HIGH"},
                },
            }
        ).encode()
        return WireAdmission(binding, hashlib.sha256(body).hexdigest(), len(body), 100, body)

    async def prepare(self, source, binding=None):
        binding = binding or self.binding
        with tempfile.TemporaryDirectory() as directory:
            registration = ProviderRegistration(Path(directory), vertex_source=source)
            resolver = registration._resolver(self.browser)
            return await prepare_vertex_evidence(
                self.wire(binding),
                CredentialLease(binding, {"access_token": "fixture", "expires_at": 1300}),
                source=resolver.vertex_source,
                clock=lambda: self.now,
            )

    async def test_registry_source_full_capacity_and_scope_isolation(self):
        source = self.source(self.signed(self.observation))
        prepared = await self.prepare(source)
        self.assertEqual(
            prepared.bounds(self.wire(self.binding), now=self.now).input_tokens, 1048576
        )
        for changes in (
            {"owner": "other"},
            {"project": "other"},
            {"connection_id": "other"},
            {"inference_principal": "other"},
            {"billing_project": "other"},
            {"authorization_generation": "other"},
        ):
            with self.assertRaises(ValueError):
                await self.prepare(source, replace(self.binding, **changes))
        self.now = 1100
        with self.assertRaises(ValueError):
            await self.prepare(source)

    async def test_no_iam_catalog_unsigned_or_ambiguous_observation(self):
        signed = self.signed(self.observation)
        for source in (
            None,
            self.source(replace(signed, signature="0" * 64)),
            self.source(self.signed(replace(self.observation, verification="countTokens"))),
            self.source(signed, signed),
        ):
            with self.assertRaises(ValueError):
                await self.prepare(source)

    def test_scope_verification_is_project_bound_and_expires(self):
        scope = CatalogScope(
            "owner",
            "connection",
            "vertex",
            "account",
            "billing-project",
            "global",
            "generation",
            "vertex-3.5-flash-global-high-2026-12-10",
        )
        signed = self.signed(self.observation)
        source = self.source(signed)
        self.assertTrue(source.verifies_scope(scope))
        self.assertTrue(source.verifies_scope(scope, "project"))
        self.assertFalse(source.verifies_scope(scope, "other"))
        for changed in (
            replace(scope, owner="other"),
            replace(scope, billing_project="other"),
            replace(scope, connection_id="other"),
            replace(scope, inference_principal="other"),
            replace(scope, authorization_generation="other"),
            replace(scope, location="us-central1"),
        ):
            self.assertFalse(source.verifies_scope(changed, "project"))
        self.assertFalse(self.source(signed, signed).verifies_scope(scope, "project"))
        self.assertFalse(
            self.source(replace(signed, signature="0" * 64)).verifies_scope(scope, "project")
        )
        self.now = 1100
        self.assertFalse(source.verifies_scope(scope))
        self.assertFalse(source.verifies_scope(scope, "project"))

    def test_auto_rechecks_locked_priority_without_redirecting_attempt(self):
        scope = CatalogScope(
            "owner",
            "connection",
            "vertex",
            "account",
            "billing-project",
            "global",
            "generation",
            "vertex-3.5-flash-global-high-2026-12-10",
        )
        source = self.source(self.signed(self.observation))
        row = DiscoveredConnection(
            ConnectionOption("owner", "connection", "gemini", "available", True), scope
        )
        sponsor = InferenceBinding(
            "owner",
            "project",
            "operation",
            "attempt",
            "sponsor",
            "openai",
            "chatgpt_sponsored",
            "sponsored",
            "sponsor-account",
            None,
            None,
            "generation",
            "gpt-5.4",
            "high",
            openai_mode="api_key",
        )
        with (
            patch("sigma.provider_inventory._live_policy", return_value=(True, False)) as role,
            patch("sigma.provider_inventory._gemini_rows_locked", return_value=()) as rows,
        ):

            def authorized(binding, preferences=()):
                return auto_dispatch_authorized(
                    self.browser, Mock(), Mock(), binding, preferences, source.verifies_scope
                )

            self.assertTrue(authorized(sponsor))
            rows.return_value = (row,)
            self.assertFalse(authorized(sponsor))
            self.assertTrue(authorized(self.binding))
            # Stale or revoked higher-priority credential must not authorize
            # the captured Vertex attempt.
            rows.return_value = (
                replace(row, scope=replace(scope, authorization_generation="changed")),
            )
            self.assertFalse(authorized(self.binding))
            self.assertTrue(authorized(sponsor))
            rows.return_value = (row,)
            role.return_value = (True, True)
            rows.return_value = (replace(row, option=replace(row.option, authorized=False)),)
            self.assertFalse(authorized(self.binding))
            self.assertTrue(authorized(sponsor))
            role.return_value = (True, False)
            rows.return_value = (row,)
            self.now = 1100
            self.assertFalse(authorized(self.binding))
            self.assertTrue(authorized(sponsor))

    async def test_explicit_grant_exact_project_actor_operation(self):
        policy = ExplicitBudgetPolicy((self.grant,))
        with (
            patch("sigma.provider_release_policy.projects.inspect_project") as inspect,
            patch("sigma.provider_release_policy.execution_locator", return_value="p.sigma"),
        ):
            inspect.return_value.project.id = "project"
            for operation in ("start", "resume"):
                self.assertIs(
                    await policy(self.browser, "project", "p", operation, "id"), self.budget
                )
            with self.assertRaises(projects.ProjectError):
                await policy(self.browser, "project", "p", "paper", "id")
            with self.assertRaises(projects.ProjectError):
                await policy(
                    BrowserAuthority("other", "epoch", "proof"), "project", "p", "start", "id"
                )
        with self.assertRaises(ValueError):
            ExplicitBudgetPolicy((self.grant, self.grant))

    def test_bootstrap_requires_explicit_quota(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            require_explicit_quota_configuration()
        with (
            patch.dict(
                os.environ,
                {
                    "SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD": "10",
                    "SIGMA_CLOUD_USER_SPEND_CEILING_USD": "1",
                    "SIGMA_CLOUD_USER_TOKEN_BUDGET": "3000000",
                    "SIGMA_CLOUD_GLOBAL_SPEND_WINDOW": "cumulative",
                },
                clear=True,
            ),
            tempfile.TemporaryDirectory() as directory,
        ):
            components = prepare_release_components(Path(directory), grants=(self.grant,))
            self.assertIsInstance(components.budget_policy, ExplicitBudgetPolicy)
            self.assertIsNone(components.registration._resolver(self.browser).vertex_source)
