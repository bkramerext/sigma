"""No paid inference: catalog policy is verified model + actual transport."""

import unittest
from dataclasses import replace

from sigma.provider_pmt import PMT, format_pmt
from sigma.provider_routing import CatalogScope, ModelEvidence, ReviewedCapability, catalog_dto


class ReasoningModeCatalog(unittest.TestCase):
    def setUp(self):
        self.scope = CatalogScope(
            "owner", "connection", "openai", "principal", None, None, "generation", "reviewed"
        )

    def dto(
        self,
        model: str,
        transport: str | None,
        *,
        verified: bool = True,
        scope: CatalogScope | None = None,
    ):
        scope = scope if scope is not None else self.scope
        capability = ReviewedCapability(model, model, (("high", "High"),), True, True)
        evidence = ModelEvidence(scope, model, True, verified, "available", True)
        return catalog_dto(
            scope=scope,
            revision="1",
            models=((capability, evidence),),
            selected_model_id=model,
            selected_thinking_id="high",
            selected_mode_id="pro",
            transport_mode=transport,
            require_streaming=False,
        )

    def test_only_reviewed_api_model_has_pro(self):
        for model in ("gpt-6.1-sol", "gpt-6-luna"):
            dto = self.dto(model, "api_key")
            self.assertEqual(
                dto["models"][0]["modes"],
                [{"id": "standard", "label": "Standard"}, {"id": "pro", "label": "Pro"}],
            )
            self.assertEqual(dto["selected_mode_id"], "pro")
        for model in ("gpt-6-astra", "gpt-6.1-sol-unreviewed"):
            self.assertEqual(
                self.dto(model, "api_key")["models"][0]["modes"],
                [{"id": "standard", "label": "Standard"}],
            )

    def test_native_unverified_and_vertex_do_not_advertise_pro(self):
        self.assertEqual(
            self.dto("gpt-6.1-sol", "chatgpt")["models"][0]["modes"],
            [{"id": "standard", "label": "Standard"}],
        )
        for dto in (
            self.dto("gpt-6.1-sol", "api_key", verified=False),
            self.dto("gpt-6.1-sol", None),
            self.dto(
                "gemini-3.5-flash",
                "gemini",
                scope=replace(self.scope, family="vertex", billing_project="p", location="global"),
            ),
        ):
            self.assertNotIn("modes", dto["models"][0])
            self.assertNotIn("selected_mode_id", dto)

    def test_pmt_standard_legacy_and_pro_provenance(self):
        standard = PMT("openai", "gpt-6.1-sol", "high", True)
        pro = replace(standard, reasoning_mode="pro")
        self.assertEqual(format_pmt(standard), "ChatGPT:Sol:High")
        self.assertEqual(format_pmt(pro), "ChatGPT:Sol:High:Pro")
        self.assertTrue(pro.sponsored)


if __name__ == "__main__":
    unittest.main()
