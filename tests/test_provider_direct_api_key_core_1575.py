"""Direct user-key route identity without live provider traffic."""

import unittest
from dataclasses import replace
from decimal import Decimal

from sigma.projects import ProjectError
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ProviderRegistration
from sigma.provider_resolver import AttemptRequest, binding_for
from sigma.provider_router import SelectedProvider
from sigma.provider_routing import CatalogScope, ConnectionOption, inventory_dto, resolve_selection
from sigma.provider_workspace_operations import _physical_kind, _selection


class DirectAPIKeyCore(unittest.TestCase):
    def test_explicit_connection_method_not_auto(self):
        account = ConnectionOption("owner", "account", "chatgpt", "available", True)
        key = ConnectionOption(
            "owner", "key", "chatgpt", "available", True, connection_method="api_key"
        )
        # Even a previous choice cannot silently select a metered key in Auto.
        self.assertEqual(
            resolve_selection(
                owner="owner",
                options=(account, key),
                requested=None,
                last_selected={"chatgpt": "key"},
                sponsor_eligible=False,
            ).effective,
            "account",
        )
        self.assertIsNone(
            resolve_selection(
                owner="owner",
                options=(key,),
                requested=None,
                last_selected={},
                sponsor_eligible=False,
            ).effective
        )
        result = inventory_dto(
            owner="owner",
            options=(account, key),
            requested="key",
            last_selected={},
            revision="1",
            sponsor_eligible=False,
        )
        self.assertEqual(result["effective_connection_id"], "key")
        self.assertEqual(result["connections"][1]["connection_method"], "api_key")
        self.assertNotIn("connection_method", result["connections"][0])
        self.assertIsNone(
            resolve_selection(
                owner="owner",
                options=(account, replace(key, health="unavailable")),
                requested="key",
                last_selected={},
                sponsor_eligible=False,
            ).effective
        )

    def test_direct_binding_uses_existing_api_key_funding(self):
        principal = "cloud_personal_api_key:" + "a" * 64
        identifier = opaque_connection_id("owner", "chatgpt", principal)
        scope = CatalogScope(
            "owner",
            identifier,
            "openai",
            principal,
            None,
            None,
            "generation",
            "openai-reviewed-2026-10-23",
        )
        selected = SelectedProvider(
            identifier,
            "chatgpt",
            "openai",
            "gpt-6.1-sol",
            "medium",
            scope,
            transport_mode="api_key",
        )
        browser = BrowserAuthority("owner", "session-generation", "fixture-proof")
        request = AttemptRequest(
            "project", "path", "job", "operation", 1, 100000, Decimal("1"), "metered"
        )
        binding = binding_for(browser, selected, request)
        self.assertEqual(
            (binding.kind, binding.funding, binding.effective_openai_mode()),
            ("api_key", "api_key", "api_key"),
        )
        self.assertEqual(binding.authorization_generation, "generation")
        self.assertFalse(selected.pmt.sponsored)
        self.assertEqual(ProviderRegistration.managed_launch_route(selected), "registered")
        for bad in (
            replace(selected, scope=replace(scope, inference_principal="a")),
            replace(selected, connection_id="unrelated"),
            replace(
                selected,
                scope=replace(scope, inference_principal="cloud_personal_api_key:other"),
            ),
        ):
            with self.subTest(bad=bad), self.assertRaises(ProjectError):
                ProviderRegistration.managed_launch_route(bad)
        self.assertEqual(ProviderRegistration.funding_for(selected), "api_key")
        with self.assertRaises(ProjectError):
            binding_for(browser, replace(selected, transport_mode="chatgpt"), request)
        with self.assertRaises(ProjectError):
            binding_for(
                browser,
                replace(
                    selected,
                    scope=replace(scope, inference_principal="cloud_service_api_key:owner"),
                ),
                request,
            )

    def test_workspace_marker_preserves_physical_payer(self):
        scope = CatalogScope(
            "owner",
            "key",
            "openai",
            "cloud_personal_api_key:owner",
            None,
            None,
            "generation",
            "catalog",
        )
        key = SelectedProvider(
            "key",
            "chatgpt",
            "openai",
            "gpt-6.1-sol",
            "medium",
            scope,
            transport_mode="api_key",
        )
        account = replace(
            key,
            connection_id="account",
            scope=replace(
                scope,
                connection_id="account",
                inference_principal="cloud_personal_chatgpt:owner:account",
            ),
            transport_mode="chatgpt",
        )
        sponsored = replace(
            key,
            connection_id="sponsor",
            kind="chatgpt_sponsored",
            scope=replace(
                scope,
                connection_id="sponsor",
                inference_principal="cloud_service_api_key:owner",
            ),
        )
        browser = BrowserAuthority("owner", "session-generation", "fixture-proof")
        request = AttemptRequest(
            "project", "path", "job", "operation", 1, 100000, Decimal("1"), "metered"
        )
        for selected, kind, funding in (
            (key, "api_key", "api_key"),
            (account, "chatgpt", "personal"),
            (sponsored, "chatgpt_sponsored", "sponsored"),
        ):
            with self.subTest(kind=kind):
                marker = _selection(selected)
                binding = binding_for(browser, selected, request)
                self.assertEqual(_physical_kind(selected), kind)
                self.assertEqual(ProviderRegistration.funding_for(selected), funding)
                self.assertEqual(binding.funding, funding)
                for field in (
                    "connection_id",
                    "family",
                    "kind",
                    "model",
                    "effort",
                    "inference_principal",
                    "billing_project",
                    "location",
                    "authorization_generation",
                ):
                    self.assertEqual(marker[field], getattr(binding, field))
        self.assertEqual(
            _selection(account),
            {
                "connection_id": "account",
                "family": "openai",
                "kind": "chatgpt",
                "model": account.model,
                "effort": account.effort,
                "selection_revision": account.selection_revision,
                "preference_revision": account.preference_revision,
                "inference_principal": account.scope.inference_principal,
                "billing_project": None,
                "location": None,
                "authorization_generation": scope.authorization_generation,
            },
        )
