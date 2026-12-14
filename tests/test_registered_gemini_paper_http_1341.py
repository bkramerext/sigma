"""Registered Gemini paper HTTP acceptance; all provider I/O is synthetic."""

import hashlib
import hmac
import json
import os
import time
from contextlib import contextmanager
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import httpx2
import test_gemini_connection as gemini_fixture
import test_provider_sponsored_route_1340 as sponsored_fixture
import test_registered_paper_http_acceptance_1341 as paper_fixture
from fastapi import FastAPI

from sigma import cloud_auth, cloud_research, cloud_workspaces, gemini_connection, paper_inference
from sigma.inference_adapter import Limits
from sigma.inference_vertex import dispatch_vertex
from sigma.provider_inventory import _VERTEX_LIST, _VERTEX_RESOURCE
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_release_policy import (
    SignedVertexObservation,
    VerifiedVertexGrantSource,
    VertexGrantObservation,
)


def make_gemini_fixture():
    class GeminiPaperFixture(sponsored_fixture.SponsoredRouteTests):
        verified_source = True
        bounded_first_call = False
        selected_model = "gemini-3.5-flash"
        selected_effort = "high"

        async def asyncSetUp(self):
            self.real_principal = cloud_auth._CURRENT_PRINCIPAL.get
            await super().asyncSetUp()
            workspace = cloud_workspaces.current()
            assert workspace is not None
            self.google = gemini_fixture.GeminiConnectionTests(
                "test_singleton_requires_confirmation_secondary_account_and_encrypted_storage"
            )
            await self.google.asyncSetUp()
            root = workspace.path
            key = root / "gemini-fixture-vault-key"
            key.write_bytes(b"g" * 32)
            key.chmod(0o600)
            client_id = "987654321-fixture.apps.googleusercontent.com"
            secret = "fixture-secret"
            origin = cloud_auth.config().origin
            assert origin is not None
            self.google.config = gemini_connection.OAuthConfig(
                client_id, secret, origin + "/api/ai/auth/callback/gemini"
            )
            os.environ.update(
                {
                    "GOOGLE_GEMINI_OAUTH_CLIENT_ID": client_id,
                    "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET": secret,
                    "SIGMA_GEMINI_VAULT_KEY_FILE": str(key),
                    "SIGMA_CLOUD_USER_TOKEN_BUDGET": "20000000",
                }
            )
            self.entitlements = []
            self.iam_checks = 0
            self.iam_http_denied = False
            self.native_iam_checks = 0
            self.denial = None
            self.denial_observed = False

            def google_http(request):
                if str(request.url).endswith(":testIamPermissions"):
                    self.iam_checks += 1
                    if self.iam_http_denied:
                        return httpx.Response(403)
                    if self.denial == "live_iam":
                        self.denial_observed = True
                if str(request.url).split("?", 1)[0] == _VERTEX_LIST:
                    self.assertEqual(request.headers["Authorization"], "Bearer fixture-access")
                    return httpx.Response(
                        200,
                        json={
                            "publisherModels": [
                                {"name": _VERTEX_RESOURCE},
                                {"name": "publishers/google/models/" + self.selected_model},
                                {"name": "publishers/google/models/unreviewed-model"},
                            ]
                        },
                    )
                return self.google.google(request)

            # Replace only the metadata/OAuth HTTP client in its own module; keep
            # service_for_verified_principal, vault, role and generation checks real.
            module_httpx = SimpleNamespace(**vars(httpx))
            module_httpx.AsyncClient = lambda **kw: httpx.AsyncClient(
                transport=httpx.MockTransport(google_http), **kw
            )
            metadata_transport = patch.object(gemini_connection, "httpx", module_httpx)
            metadata_transport.start()
            self.addCleanup(metadata_transport.stop)
            assert self.principal is not None
            async with gemini_connection.service_for_verified_principal(
                self.principal, browser_binding=self.raw
            ) as service:
                started = await service.begin(self.raw)
                self.google.nonce = parse_qs(urlsplit(started["authorization_url"]).query)["nonce"][
                    0
                ]
                result = await service.finish(
                    self.raw, started["state"], started["state"], code="fixture-code"
                )
                confirmed = await service.confirm(
                    result["pending_id"],
                    self.raw,
                    "first-project",
                    "global",
                    operation_id=str(uuid4()),
                )
                self.connection = confirmed["connection_id"]
                self.access = await service.access(self.connection)
                self.assertEqual(self.access.account_subject, self.google.subject)
                self.assertEqual(self.access.project_id, "first-project")
                self.assertEqual(self.access.location, "global")
            self.root = root
            self.native_iam_checks = self.iam_checks
            self.observation_time = int(time.time())
            self.configure_source()

        def configure_source(self):
            if self.bounded_first_call:
                self.registration = ProviderRegistration(self.root, bounded_vertex_admission=True)
                return
            if not self.verified_source:
                self.registration = ProviderRegistration(self.root)
                return
            observation = VertexGrantObservation(
                self.owner,
                self.view.project.id,
                self.connection,
                self.access.account_subject,
                self.access.project_id,
                self.access.location,
                self.access.credential_generation,
                "gemini-3.5-flash",
                "high",
                self.observation_time,
                self.observation_time + 300,
                "synthetic-verified-generation-observation",
                "successful_generation",
            )
            if self.denial == "billing_project":
                observation = replace(observation, billing_project="other-project")
            elif self.denial == "credential_generation":
                observation = replace(observation, authorization_generation="expired-generation")
            elif self.denial == "expired":
                observation = replace(observation, expires_at=self.observation_time)
            elif self.denial == "project":
                observation = replace(observation, project="different-sigma-project")
            key = b"fixture-only-verifier-key-00000000"
            signature = hmac.new(key, observation.canonical(), hashlib.sha256).hexdigest()
            if self.denial == "signature":
                signature = "0" * 64
            observations = (
                ()
                if self.denial == "missing"
                else (SignedVertexObservation(observation, signature),)
            )
            fixture = self

            class ObservedSource(VerifiedVertexGrantSource):
                def verifies_scope(self, scope, project_id=None):
                    result = super().verifies_scope(scope, project_id)
                    if not result:
                        fixture.denial_observed = True
                    return result

                async def __call__(self, wire, lease):
                    result = await super().__call__(wire, lease)
                    binding = wire.binding
                    fixture.assertEqual(lease.binding, binding)
                    fixture.assertEqual(binding.project, fixture.view.project.id)
                    fixture.assertEqual(binding.connection_id, fixture.connection)
                    fixture.assertEqual(binding.billing_project, fixture.access.project_id)
                    fixture.assertEqual(binding.inference_principal, fixture.access.account_subject)
                    fixture.assertEqual(
                        binding.authorization_generation, fixture.access.credential_generation
                    )
                    fixture.assertEqual(
                        lease.credential["access_token"], fixture.access.access_token
                    )
                    fixture.assertEqual(hashlib.sha256(wire.body).hexdigest(), wire.body_sha256)
                    fixture.entitlements.append((binding.attempt_id, wire.body_sha256))
                    return result

            source = ObservedSource(verifier_key=key, observations=observations)
            self.registration = ProviderRegistration(
                self.root, vertex_source=source, vertex_scope_verifier=source.verifies_scope
            )

        async def select_gemini(self):
            app = FastAPI()
            app.include_router(self.registration.router())
            app.middleware("http")(cloud_auth.middleware)
            workspace = cloud_workspaces.current()
            assert workspace is not None
            prefix = "/api/ai/providers"
            with (
                patch.object(cloud_auth, "current_principal", self.real_principal),
                patch.object(cloud_workspaces, "workspace_for_subject", return_value=workspace),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://localhost:9999",
                    cookies={"sigma_session": self.raw},
                    headers={"Origin": "http://localhost:9999"},
                ) as client:
                    inventory = await client.get(prefix)
                    self.assertEqual(inventory.status_code, 200, inventory.text)
                    chosen = await client.post(
                        prefix + "/select",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": inventory.json()["revision"],
                            "connection_id": self.connection,
                        },
                    )
                    self.assertEqual(chosen.status_code, 200, chosen.text)
                    self.assertEqual(
                        chosen.json()["status"], "applied" if self.verified_source else "rejected"
                    )
                    catalog = await client.get(f"{prefix}/{self.connection}/models")
                    self.assertEqual(catalog.status_code, 200, catalog.text)
                    model = next(
                        row for row in catalog.json()["models"] if row["id"] == self.selected_model
                    )
                    self.assertEqual(
                        model["availability"], "available" if self.verified_source else "advertised"
                    )
                    self.assertNotIn(
                        "unreviewed-model", [row["id"] for row in catalog.json()["models"]]
                    )
                    if not self.bounded_first_call:
                        self.assertEqual([effort["id"] for effort in model["efforts"]], ["high"])
                    else:
                        self.assertFalse(model["generation_verified"])
                        self.assertTrue(model["admission_eligible"])
                    selected = await client.put(
                        f"{prefix}/{self.connection}/preferences",
                        json={
                            "operation_id": str(uuid4()),
                            "expected_revision": catalog.json()["revision"],
                            "model_id": self.selected_model,
                            "thinking_id": self.selected_effort,
                        },
                    )
                    self.assertEqual(selected.status_code, 200, selected.text)
                    if not self.verified_source:
                        self.assertNotEqual(selected.json()["status"], "applied")
                        preference = self.registration.store.preference(self.owner, self.connection)
                        self.assertIsNone(preference.model_id)
                        self.assertEqual(self.entitlements, [])
                        return
                    self.assertEqual(selected.json()["status"], "applied")
                    current = await client.get(prefix)
                    self.assertEqual(current.json()["effective_connection_id"], self.connection)

    return GeminiPaperFixture("test_registered_paper_rejects_inflated_output_cap")


class GeminiPaperHTTPAcceptance(paper_fixture.RegisteredPaperHTTPAcceptance):
    real_pdf = False

    def make_fixture(self):
        return make_gemini_fixture()

    async def select_fixture(self, fixture):
        await fixture.select_gemini()

    def execution_budget(self):
        # Each Vertex call conservatively reserves the full documented context.
        # Synthetic trusted caps are deliberately explicit; no production quota.
        return ExecutionBudget(
            12, 20000000, Decimal(100), "all_provider", Limits(30, 4000000, 2000000, 128000)
        )

    async def cleanup_fixture(self, fixture):
        try:
            if hasattr(fixture, "google"):
                await fixture.google.client.aclose()
                fixture.google.tmp.cleanup()
        finally:
            fixture.doCleanups()

    @contextmanager
    def provider_transport(self, fixture, respond):
        async def adapter(binding, **kwargs):
            stage = {
                "PaperDraft": "sigma_research_paper",
                "TeXProofreadResult": "sigma_tex_proofread_patches",
                "ProjectPaperJudgment": "sigma_paper_score_v4",
                "PaperJudgment": "sigma_paper_score_v4",
                "Explanation": "sigma_paper_eli5_v2",
                "PaperPreviewMarkdown": "sigma_paper_preview_markdown",
            }[kwargs["schema"].__name__]

            expected_model, expected_effort = fixture.selected_model, fixture.selected_effort
            if stage in ("sigma_paper_eli5_v2", "sigma_paper_preview_markdown") and (
                fixture.selected_model in ("gemini-4-argon", "gemini-4-neon")
            ):
                expected_model, expected_effort = "gemini-3.5-flash", "medium"

            async def handler(request):
                self.assertEqual(request.url.host, "aiplatform.googleapis.com")
                self.assertIn("/projects/first-project/locations/global/", request.url.path)
                self.assertIn(f"/models/{expected_model}:", request.url.path)
                self.assertEqual(binding.model, expected_model)
                self.assertEqual(binding.effort, expected_effort)
                self.assertEqual(
                    json.loads(request.content)["generationConfig"]["thinkingConfig"],
                    {"thinkingLevel": expected_effort.upper()},
                )
                self.assertEqual(request.headers["Authorization"], "Bearer fixture-access")
                digest = hashlib.sha256(request.content).hexdigest()
                if fixture.bounded_first_call:
                    self.assertEqual(fixture.entitlements, [])
                    self.assertGreater(fixture.iam_checks, fixture.native_iam_checks)
                    fixture.native_iam_checks = fixture.iam_checks
                else:
                    self.assertIn((binding.attempt_id, digest), fixture.entitlements)
                with cloud_research._transaction() as db:
                    row = db.execute(
                        "SELECT state,wire_sha,input_bound,funding FROM provider_attempts_v1 "
                        "WHERE attempt_id=?",
                        (binding.attempt_id,),
                    ).fetchone()
                    self.assertEqual(tuple(row), ("intent", digest, 1048576, "google_project"))
                response = {
                    "responseId": binding.attempt_id,
                    "modelVersion": binding.model,
                    "candidates": [
                        {
                            "content": {"role": "model", "parts": [{"text": respond(stage)}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 100,
                        "candidatesTokenCount": 50,
                        "thoughtsTokenCount": 0,
                        "cachedContentTokenCount": 0,
                        "totalTokenCount": 150,
                    },
                }
                if fixture.selected_model == "gemini-3.7-flash":
                    # Same omitted-cache terminal receipt as the first real
                    # generation, across streamed papers and auxiliary calls.
                    del response["usageMetadata"]["cachedContentTokenCount"]
                    if fixture.bounded_first_call and stage == "sigma_research_paper":
                        # Exercise long-context publication with unknown cache
                        # split. The original receipt must remain unmodified.
                        response["usageMetadata"]["promptTokenCount"] = 7000
                        response["usageMetadata"]["totalTokenCount"] = 7050
                if kwargs.get("stream"):
                    return httpx2.Response(
                        200,
                        headers={"Content-Type": "text/event-stream"},
                        content=("data: " + json.dumps(response) + "\n\n").encode(),
                    )
                return httpx2.Response(200, json=response)

            kwargs["transport"] = httpx2.MockTransport(handler)
            return await dispatch_vertex(binding, **kwargs)

        with (
            patch.object(paper_inference, "dispatch_vertex", side_effect=adapter),
            patch.object(
                paper_inference, "dispatch_openai", side_effect=AssertionError("Provider fallback")
            ),
        ):
            yield

    def assert_provider_rows(self, rows, fixture, db):
        for row in rows:
            if fixture.selected_model == "gemini-3.7-flash" and fixture.bounded_first_call:
                self.assertIn(
                    tuple(row)[4:],
                    (
                        ("settled", "google_project", 100, 50, "terminal", 100, 50),
                        ("settled", "google_project", 7000, 50, "terminal", 7000, 50),
                    ),
                )
            else:
                self.assertEqual(
                    tuple(row)[4:], ("settled", "google_project", 100, 50, "terminal", 100, 50)
                )
        for row in rows:
            attempt = row[3]
            charge = db.execute(
                "SELECT p.held_units,p.charged_units,c.amount_usd,c.maximum_liability_usd,"
                "b.binding_json FROM provider_attempts_v1 p "
                "JOIN calls c ON c.call_id=p.attempt_id "
                "JOIN provider_binding_evidence_v1 b ON b.attempt_id=p.attempt_id "
                "WHERE p.attempt_id=?",
                (attempt,),
            ).fetchone()
            self.assertGreater(charge[0], 0)
            self.assertGreater(charge[1], 0)
            self.assertEqual(tuple(charge)[2:4], (0, 0))
            binding = json.loads(charge[4])
            self.assertEqual(binding["owner"], fixture.owner)
            self.assertEqual(binding["connection_id"], fixture.connection)
            self.assertEqual(binding["billing_project"], "first-project")
            self.assertEqual(binding["inference_principal"], fixture.access.account_subject)
            if fixture.selected_model == "gemini-3.7-flash":
                receipt = db.execute(
                    "SELECT r.cached_input_tokens FROM provider_receipt_evidence_v1 r "
                    "JOIN provider_attempts_v1 p ON p.attempt_id=r.attempt_id "
                    "AND p.receipt_digest=r.digest WHERE p.attempt_id=?",
                    (attempt,),
                ).fetchone()
                self.assertEqual(tuple(receipt), (None,))
                estimated = Decimal("0.010875") if row[6] == 7000 else Decimal("0.000525")
                self.assertEqual(charge[1], cloud_research._money_units(estimated, upward=True))

    def configure_denial(self, fixture, denial):
        fixture.denial = denial
        if denial == "live_iam":
            fixture.google.granted = []
        fixture.configure_source()

    def assert_denial_observed(self, fixture):
        self.assertTrue(fixture.denial_observed)

    async def test_advertised_catalog_without_entitlement_cannot_select_model(self):
        fixture = self.make_fixture()
        fixture.verified_source = False
        environment = dict(os.environ)
        try:
            await fixture.asyncSetUp()
            await self.select_fixture(fixture)
        finally:
            try:
                await self.cleanup_fixture(fixture)
            finally:
                os.environ.clear()
                os.environ.update(environment)

    async def test_missing_or_mismatched_entitlement_cannot_send(self):
        for denial in (
            "missing",
            "billing_project",
            "credential_generation",
            "expired",
            "signature",
            "project",
        ):
            with self.subTest(denial=denial):
                await self.exercise_paper(recover_score=False, denial=denial)

    async def test_bounded_first_call_without_signed_generation_observation(self):
        fixture = make_gemini_fixture()
        fixture.bounded_first_call = True
        with patch.object(self, "make_fixture", return_value=fixture):
            await self.exercise_paper(recover_score=False, real_pdf=self.real_pdf)

    async def test_dynamic_model_and_effort_native_paper(self):
        for model, effort in (
            ("gemini-3.7-flash", "low"),
            ("gemini-3.8-flash", "medium"),
            ("gemini-4-argon", "low"),
            ("gemini-4-neon", "xhigh"),
        ):
            with self.subTest(model=model, effort=effort):
                fixture = make_gemini_fixture()
                fixture.bounded_first_call = True
                fixture.selected_model = model
                fixture.selected_effort = effort
                with patch.object(self, "make_fixture", return_value=fixture):
                    await self.exercise_paper(recover_score=False, real_pdf=self.real_pdf)

    async def test_bounded_first_call_denies_revoked_iam_before_claim(self):
        fixture = make_gemini_fixture()
        fixture.bounded_first_call = True
        with patch.object(self, "make_fixture", return_value=fixture):
            await self.exercise_paper(recover_score=False, denial="live_iam")

    async def test_generation_score_explanation_and_cached_http_replay(self):
        await self.exercise_paper(recover_score=False, real_pdf=self.real_pdf)

    async def test_published_score_failure_recovers_without_regenerating_pdf(self):
        await self.exercise_paper(recover_score=True, real_pdf=self.real_pdf)

    async def test_changed_cap_cannot_mutate_interrupted_paper(self):
        await self.exercise_paper(
            recover_score=False, interrupt=True, real_pdf=self.real_pdf, cancel=True
        )
