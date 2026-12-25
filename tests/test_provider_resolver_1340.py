"""Provider-free exact route identity and OpenAI credential fence checks."""

import unittest
from dataclasses import replace
from decimal import Decimal

from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ProviderRegistration
from sigma.provider_resolver import AttemptRequest, binding_for
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope


class ResolverTests(unittest.TestCase):
    def test_new_attempt_changes_payer_only_for_fresh_selection(self):
        browser = BrowserAuthority("owner", "epoch", "proof")
        request = AttemptRequest(
            "p", "/project.sigma", "job", "op", 10, 1000, Decimal(1), "metered"
        )
        scope = CatalogScope("owner", "connection", "openai", "a", None, None, "g", "v")
        personal = SelectedProvider("connection", "chatgpt", "openai", "m", "high", scope)
        first = binding_for(browser, personal, request)
        sponsor_scope = replace(scope, connection_id="sponsor", inference_principal="b")
        sponsor = SelectedProvider(
            "sponsor", "chatgpt_sponsored", "openai", "m", "high", sponsor_scope
        )
        second = binding_for(browser, sponsor, request)
        self.assertNotEqual(first.attempt_id, second.attempt_id)
        self.assertEqual(first.funding, "personal")
        self.assertEqual(second.funding, "sponsored")
        self.assertEqual(first.operation_id, second.operation_id)
        self.assertEqual(first.inference_principal, "a")
        self.assertEqual(second.inference_principal, "b")

    def test_explicit_sponsored_plan_never_becomes_api_billing(self):
        browser = BrowserAuthority("owner", "epoch", "proof")
        request = AttemptRequest(
            "p", "/project.sigma", "job", "op", 10, 1000, Decimal(1), "metered"
        )
        scope = CatalogScope("owner", "sponsor", "openai", "a", None, None, "g", "v")
        plan = SelectedProvider(
            "sponsor",
            "chatgpt_sponsored",
            "openai",
            "m",
            "high",
            scope,
            transport_mode="chatgpt",
        )
        native = binding_for(browser, plan, request)
        api = binding_for(browser, replace(plan, transport_mode="api_key"), request)
        self.assertEqual(native.funding, "sponsored")
        self.assertEqual(api.funding, "sponsored")
        self.assertEqual(native.effective_openai_mode(), "chatgpt")
        self.assertEqual(api.effective_openai_mode(), "api_key")
        self.assertNotEqual(native.native_scope(), api.native_scope())
        with self.assertRaises(ProjectError):
            binding_for(browser, replace(plan, transport_mode="gemini"), request)
        with self.assertRaises(ProjectError):
            binding_for(browser, replace(plan, family="vertex"), request)

    def test_personal_cannot_be_bound_to_api_billing(self):
        browser = BrowserAuthority("owner", "epoch", "proof")
        request = AttemptRequest(
            "p", "/project.sigma", "job", "op", 10, 1000, Decimal(1), "metered"
        )
        scope = CatalogScope("owner", "personal", "openai", "a", None, None, "g", "v")
        selected = SelectedProvider(
            "personal",
            "chatgpt",
            "openai",
            "m",
            "high",
            scope,
            transport_mode="api_key",
        )
        with self.assertRaises(ProjectError):
            binding_for(browser, selected, request)

    def test_managed_launch_route_never_substitutes_payer(self):
        scope = CatalogScope("owner", "connection", "openai", "a", None, None, "g", "v")
        personal = SelectedProvider(
            "connection", "chatgpt", "openai", "m", "high", scope, transport_mode="chatgpt"
        )
        sponsor = replace(personal, kind="chatgpt_sponsored")
        vertex = replace(
            personal,
            kind="gemini",
            family="vertex",
            scope=replace(scope, family="vertex", billing_project="p", location="global"),
            transport_mode="gemini",
        )
        for selected, route, funding in (
            (personal, "native_personal", "personal"),
            (sponsor, "native_sponsored", "sponsored"),
            (replace(sponsor, transport_mode="api_key"), "registered", "sponsored"),
            (vertex, "registered", "google_project"),
        ):
            with self.subTest(route=route, mode=selected.transport_mode):
                self.assertEqual(ProviderRegistration.managed_launch_route(selected), route)
                self.assertEqual(ProviderRegistration.funding_for(selected), funding)
        for invalid in (
            replace(personal, transport_mode=None),
            replace(personal, transport_mode="api_key"),
            replace(sponsor, transport_mode=None),
            replace(sponsor, transport_mode="gemini"),
            replace(vertex, transport_mode="chatgpt"),
            replace(vertex, transport_mode=None),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ProjectError):
                ProviderRegistration.managed_launch_route(invalid)

    def test_vertex_binding_preserves_exact_project_principal_and_transport(self):
        browser = BrowserAuthority("owner", "epoch", "proof")
        request = AttemptRequest(
            "p",
            "/project.sigma",
            "job",
            "op",
            10,
            1000,
            Decimal(1),
            "metered",
            attempt_id="original-attempt",
        )
        scope = CatalogScope(
            "owner", "vertex", "vertex", "google-principal", "billed-project", "global", "g", "v"
        )
        selected = SelectedProvider(
            "vertex", "gemini", "vertex", "m", "high", scope, transport_mode="gemini"
        )
        result = binding_for(browser, selected, request)
        self.assertEqual(result.family, "vertex")
        self.assertEqual(result.kind, "gemini")
        self.assertEqual(result.funding, "google_project")
        self.assertEqual(result.inference_principal, "google-principal")
        self.assertEqual(result.billing_project, "billed-project")
        self.assertEqual(result.location, "global")
        self.assertEqual(result.attempt_id, "original-attempt")
        self.assertEqual(result.authorization_generation, "g")
        with self.assertRaises(ProjectError):
            binding_for(browser, replace(selected, transport_mode="api_key"), request)

    def test_foreign_scope_rejected(self):
        browser = BrowserAuthority("owner", "epoch", "proof")
        request = AttemptRequest(
            "p", "/project.sigma", "job", "op", 10, 1000, Decimal(1), "metered"
        )
        scope = CatalogScope("foreign", "c", "openai", "a", None, None, "g", "v")
        with self.assertRaises(ProjectError):
            binding_for(
                browser,
                SelectedProvider("c", "chatgpt", "openai", "m", "high", scope),
                request,
            )


if __name__ == "__main__":
    unittest.main()
