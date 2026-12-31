"""Offline regressions for the detached catalog and pricing follow-up."""

import asyncio
import hashlib
import json
import unittest
from dataclasses import replace
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx

from sigma.cloud_workspaces import Workspace
from sigma.gemini_connection import GeminiAccess, GeminiService, OAuthConfig
from sigma.inference_adapter import InferenceBinding, ProviderRateLimitError, WireAdmission
from sigma.personal_vault import Vault
from sigma.provider_accounting import Tariff, maximum_liability, usage_cost
from sigma.provider_catalog_cache import CatalogCache
from sigma.provider_inventory import (
    _VERTEX_REVISION,
    DiscoveredConnection,
    _vertex_catalog_rows,
    discover_catalog,
    reviewed_vertex_capability,
)
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_pricing import reviewed_vertex_bounds
from sigma.provider_routing import CatalogScope, ConnectionOption, model_availability


class CatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_family_dispatch_retains_shared_authority_fence(self):
        browser = BrowserAuthority("owner", "epoch", "proof")
        workspace = Workspace("w", "subject-hash", Path("/unused"), verified_subject="owner")
        openai = DiscoveredConnection(
            ConnectionOption("owner", "openai-id", "chatgpt", "available", True),
            CatalogScope("owner", "openai-id", "openai", "principal", None, None, "g", "v"),
        )
        vertex = DiscoveredConnection(
            ConnectionOption("owner", "vertex-id", "gemini", "available", True),
            CatalogScope(
                "owner", "vertex-id", "vertex", "google-principal", "billed", "global", "g", "v"
            ),
        )
        cache = CatalogCache()
        openai_driver = AsyncMock(return_value=())
        vertex_driver = AsyncMock(return_value=())
        with (
            patch(
                "sigma.provider_inventory.cloud_auth.verified_provider_session_generation",
                return_value="epoch",
            ),
            patch("sigma.provider_inventory.cloud_workspaces.current", return_value=workspace),
            patch.dict(
                "sigma.provider_inventory._CATALOG_DRIVERS",
                {"openai": openai_driver, "vertex": vertex_driver},
                clear=True,
            ),
        ):
            self.assertEqual(await discover_catalog(browser, openai, cache), ())
            self.assertEqual(await discover_catalog(browser, vertex, cache), ())
            with self.assertRaisesRegex(ValueError, "scope unavailable"):
                await discover_catalog(replace(browser, owner="foreign"), vertex, cache)
            with self.assertRaisesRegex(ValueError, "session changed"):
                await discover_catalog(replace(browser, generation="changed"), vertex, cache)
        openai_driver.assert_awaited_once_with(browser, openai, cache, workspace)
        vertex_driver.assert_awaited_once_with(browser, vertex, cache, workspace)

    async def test_cancel_suppression_cannot_escape_capacity(self):
        cache = CatalogCache(max_inflight=1)
        scope = CatalogScope("o", "c", "openai", "p", None, None, "g", "v")
        other = CatalogScope("o", "d", "openai", "p", None, None, "g", "v")
        entered = asyncio.Event()
        cancelled = asyncio.Event()
        finish = asyncio.Event()

        async def load():
            entered.set()
            try:
                await asyncio.Future()
                raise AssertionError("Cancellation fixture unexpectedly resumed")
            except asyncio.CancelledError:
                cancelled.set()
                await finish.wait()
                return ()

        task = asyncio.create_task(cache.get(scope, load))
        await entered.wait()
        cache.invalidate(scope)
        await cancelled.wait()
        try:
            with self.assertRaises(RuntimeError):
                await cache.get(other, load)
        finally:
            finish.set()
        with self.assertRaises(RuntimeError):
            await task

    async def test_timeout_suppression_does_not_publish(self):
        cache = CatalogCache(deadline=0.01)
        scope = CatalogScope("o", "c", "openai", "p", None, None, "g", "v")

        async def load():
            try:
                await asyncio.Future()
                raise AssertionError("Cancellation fixture unexpectedly resumed")
            except asyncio.CancelledError:
                return ()

        with self.assertRaises(TimeoutError):
            await cache.get(scope, load)


class AccountingTests(unittest.TestCase):
    def test_ambient_decimal_context_cannot_lower_liability(self):
        tariff = Tariff(
            "v",
            Decimal("2.123456789"),
            Decimal("3.123456789"),
            Decimal("1.123456789"),
            Decimal("3.123456789"),
        )
        expected = maximum_liability(tariff, 123456, 56789)
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(maximum_liability(tariff, 123456, 56789), expected)
            self.assertEqual(
                usage_cost(
                    tariff,
                    input_tokens=123456,
                    output_tokens=56789,
                    cached_input_tokens=0,
                    reasoning_output_tokens=0,
                ),
                expected,
            )


VERTEX_SCOPE = CatalogScope(
    "owner",
    "connection",
    "vertex",
    "account",
    "billing-project",
    "global",
    "generation",
    _VERTEX_REVISION,
)
VERTEX_ACCESS = GeminiAccess(
    "connection", "generation", "account", "billing-project", "global", "fixture-token", 2**40
)
VERTEX_BINDING = InferenceBinding(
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


class VertexCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_metadata_transport_is_scoped_and_advertised_only(self):
        requests = []

        async def handler(request):
            requests.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.host, "aiplatform.googleapis.com")
            self.assertEqual(request.url.path, "/v1beta1/publishers/google/models")
            self.assertEqual(request.headers["authorization"], "Bearer fixture-token")
            if len(requests) == 1:
                return httpx.Response(
                    200,
                    json={
                        "publisherModels": [{"name": "publishers/google/models/unreviewed"}],
                        "nextPageToken": "next",
                    },
                )
            self.assertEqual(request.url.params["pageToken"], "next")
            return httpx.Response(
                200,
                json={"publisherModels": [{"name": "publishers/google/models/gemini-3.5-flash"}]},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = GeminiService(
                "owner",
                "owner@example.invalid",
                OAuthConfig("id", "secret", "https://invalid"),
                Mock(spec=Vault),
                client,
            )
            rows = await _vertex_catalog_rows(VERTEX_SCOPE, service, VERTEX_ACCESS)
            with self.assertRaisesRegex(ValueError, "generation changed"):
                await _vertex_catalog_rows(
                    replace(VERTEX_SCOPE, billing_project="other"), service, VERTEX_ACCESS
                )
        self.assertEqual(len(requests), 2)
        capability, evidence = rows[0]
        self.assertEqual(capability.model_id, "gemini-3.5-flash")
        self.assertFalse(evidence.access_verified)
        self.assertEqual(
            model_availability(capability, evidence, scope=VERTEX_SCOPE, require_streaming=True),
            "advertised",
        )

    async def test_scoped_denial_and_transient_status_never_verify_access(self):
        for status, expected in ((404, "unavailable"), (429, "temporarily_throttled")):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _, code=status: httpx.Response(code))
            ) as client:
                service = GeminiService(
                    "owner",
                    "owner@example.invalid",
                    OAuthConfig("id", "secret", "https://invalid"),
                    Mock(spec=Vault),
                    client,
                )
                ((capability, evidence),) = await _vertex_catalog_rows(
                    VERTEX_SCOPE, service, VERTEX_ACCESS
                )
            self.assertFalse(evidence.access_verified)
            self.assertEqual(
                model_availability(
                    capability, evidence, scope=VERTEX_SCOPE, require_streaming=True
                ),
                expected,
            )


class VertexPricingTests(unittest.TestCase):
    def wire(self, **extra):
        body = json.dumps(
            {
                "contents": [{"role": "user", "parts": [{"text": "fixture"}]}],
                "generationConfig": {
                    "maxOutputTokens": 1000,
                    "thinkingConfig": {"thinkingLevel": "HIGH"},
                },
                **extra,
            }
        ).encode()
        return WireAdmission(
            VERTEX_BINDING, hashlib.sha256(body).hexdigest(), len(body), 1000, body
        )

    def test_documented_inclusive_tariff_and_conservative_bound(self):
        bounds = reviewed_vertex_bounds(self.wire())
        assert isinstance(bounds.tariff, Tariff)
        self.assertEqual((bounds.input_tokens, bounds.output_tokens), (1_048_576, 1000))
        self.assertEqual(
            maximum_liability(bounds.tariff, bounds.input_tokens, bounds.output_tokens),
            Decimal("1.581864"),
        )
        self.assertEqual(
            usage_cost(
                bounds.tariff,
                input_tokens=120,
                output_tokens=80,
                cached_input_tokens=20,
                reasoning_output_tokens=40,
            ),
            Decimal("0.000873"),
        )
        self.assertIsNone(
            usage_cost(
                bounds.tariff,
                input_tokens=120,
                output_tokens=80,
                cached_input_tokens=None,
                reasoning_output_tokens=40,
            )
        )
        capability = reviewed_vertex_capability(VERTEX_BINDING)
        self.assertEqual(capability.thinking_level, "HIGH")
        self.assertTrue(capability.supports_stream)

    def test_actual_rate_limit_projection(self):
        limited = ProviderRateLimitError("gemini", 17)
        self.assertEqual(
            limited.availability(),
            {
                "provider": "gemini",
                "code": "provider_rate_limit",
                "scope": "provider",
                "message": str(limited),
                "retry_after_seconds": 17,
            },
        )
        self.assertNotIn(
            "retry_after_seconds", ProviderRateLimitError("gemini", None).availability()
        )

    def test_dynamic_native_bounds_match_model_and_effort(self):
        for model, effort, rate in (
            ("gemini-3.8-flash", "medium", "7.50"),
            ("gemini-4-argon", "low", "20.00"),
            ("gemini-4-neon", "xhigh", "15.00"),
        ):
            binding = replace(VERTEX_BINDING, model=model, effort=effort)
            wire = self.wire(
                generationConfig={
                    "maxOutputTokens": 1000,
                    "thinkingConfig": {"thinkingLevel": effort.upper()},
                }
            )
            bounds = reviewed_vertex_bounds(replace(wire, binding=binding))
            assert isinstance(bounds.tariff, Tariff)
            self.assertEqual(bounds.output_tokens, 1000)
            self.assertEqual(reviewed_vertex_capability(binding).thinking_level, effort.upper())
            self.assertEqual(
                usage_cost(
                    bounds.tariff,
                    input_tokens=0,
                    output_tokens=1_000_000,
                    cached_input_tokens=0,
                    reasoning_output_tokens=0,
                ),
                Decimal(rate),
            )
        for model, effort in (("gemini-4-argon", "xhigh"), ("gemini-3.8-flash", "minimal")):
            binding = replace(VERTEX_BINDING, model=model, effort=effort)
            with self.assertRaises(ValueError):
                reviewed_vertex_capability(binding)

    def test_unreviewed_billable_categories_and_capability_fail_closed(self):
        for extra in (
            {"cachedContent": "cache"},
            {"tools": [{"googleSearch": {}}]},
            {"contents": [{"role": "user", "parts": [{"fileData": {"fileUri": "gs://x"}}]}]},
            {"generationConfig": {"maxOutputTokens": 1000, "candidateCount": 2}},
            {"serviceTier": "priority"},
        ):
            with self.assertRaises(ValueError):
                reviewed_vertex_bounds(self.wire(**extra))
        wire = self.wire()
        with self.assertRaises(ValueError):
            reviewed_vertex_bounds(replace(wire, body_sha256="invalid"))
        for binding in (
            replace(VERTEX_BINDING, model="unreviewed"),
            replace(VERTEX_BINDING, location="us"),
            replace(VERTEX_BINDING, effort="xhigh"),
        ):
            with self.assertRaises(ValueError):
                reviewed_vertex_capability(binding)
            with self.assertRaises(ValueError):
                reviewed_vertex_bounds(replace(wire, binding=binding))


if __name__ == "__main__":
    unittest.main()
