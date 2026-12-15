"""Offline exact-catalog policy controls, without provider calls."""

import unittest
from dataclasses import replace

from sigma.auxiliary_pmt import choose_auxiliary_pair, derive_auxiliary_pmt
from sigma.provider_pmt import PMT, format_pmt
from sigma.provider_routing import CatalogScope, ModelEvidence, ReviewedCapability
from sigma.provider_vertex_models import VERTEX_MODELS
from sigma.research_sessions import TOKEN_PRICES_PER_MILLION


def scope(family="openai"):
    return CatalogScope(
        "owner",
        "connection",
        family,
        "principal",
        "billing-project" if family == "vertex" else None,
        "global" if family == "vertex" else None,
        "generation",
        "revision",
    )


def row(catalog_scope, model, *, efforts=("medium", "high"), available=True, streaming=True):
    return (
        ReviewedCapability(
            model, model, tuple((effort, effort) for effort in efforts), True, streaming
        ),
        ModelEvidence(catalog_scope, model, True, available, "available"),
    )


class AuxiliaryPMTTests(unittest.TestCase):
    def choose(self, catalog_scope, model, rows, *, task="paper_eli5", effort="high"):
        return choose_auxiliary_pair(
            task,
            scope=catalog_scope,
            model=model,
            effort=effort,
            models=tuple(rows),
            require_streaming=True,
        )

    def test_openai_adjacent_lower_tier_and_medium(self):
        current = scope()
        rows = [row(current, model) for model in TOKEN_PRICES_PER_MILLION]
        self.assertEqual(self.choose(current, "gpt-6-astra", rows), ("gpt-6.1-sol", "medium"))
        self.assertEqual(self.choose(current, "gpt-6.1-sol", rows), ("gpt-6-luna", "medium"))
        self.assertEqual(self.choose(current, "gpt-6-luna", rows), ("gpt-6-luna", "high"))

    def test_vertex_price_tier_mapping_and_same_tier_preservation(self):
        current = scope("vertex")
        rows = [
            row(current, model, efforts=entry.efforts) for model, entry in VERTEX_MODELS.items()
        ]
        for model in ("gemini-4-argon", "gemini-4-carbon"):
            self.assertEqual(self.choose(current, model, rows), ("gemini-4-neon", "medium"))
        self.assertEqual(
            self.choose(current, "gemini-4-neon", rows), ("gemini-3.5-flash", "medium")
        )
        for model in ("gemini-3.5-flash", "gemini-4-hydrogen"):
            self.assertEqual(self.choose(current, model, rows), (model, "high"))

    def test_every_derived_pair_is_strictly_cheaper_at_reviewed_rates(self):
        current = scope()
        for model, source in TOKEN_PRICES_PER_MILLION.items():
            for candidate, target in TOKEN_PRICES_PER_MILLION.items():
                rows = [row(current, model), row(current, candidate)]
                chosen, effort = self.choose(current, model, rows)
                if chosen != model:
                    self.assertEqual(effort, "medium")
                    self.assertEqual(chosen, candidate)
                    self.assertLess(target["input"], source["input"])
                    self.assertLess(target["output"], source["output"])
                    self.assertLessEqual(target["cached_input"], source["cached_input"])
                    self.assertLessEqual(target["cache_write"], source["cache_write"])
        current = scope("vertex")
        for model, source in VERTEX_MODELS.items():
            for candidate, target in VERTEX_MODELS.items():
                rows = [row(current, model), row(current, candidate)]
                chosen, effort = self.choose(current, model, rows)
                if chosen != model:
                    self.assertEqual(effort, "medium")
                    self.assertEqual(chosen, candidate)
                    self.assertLess(target.tariff.input_rate, source.tariff.input_rate)
                    self.assertLess(target.tariff.output_rate, source.tariff.output_rate)
                    target_cache = target.tariff.cached_input_rate
                    source_cache = source.tariff.cached_input_rate
                    assert target_cache is not None and source_cache is not None
                    self.assertLessEqual(target_cache, source_cache)

    def test_unavailable_or_foreign_candidate_does_not_substitute(self):
        current = scope()
        configured = row(current, "gpt-6.1-sol")
        candidate = row(current, "gpt-6-luna")
        for invalid in (
            row(current, "gpt-6-luna", available=False),
            row(current, "gpt-6-luna", efforts=("high",)),
            row(current, "gpt-6-luna", streaming=False),
            row(replace(current, connection_id="different"), "gpt-6-luna"),
            row(replace(current, authorization_generation="old"), "gpt-6-luna"),
            (candidate[0], replace(candidate[1], health="temporarily_throttled")),
        ):
            self.assertEqual(
                self.choose(current, "gpt-6.1-sol", [configured, invalid]),
                ("gpt-6.1-sol", "high"),
            )

    def test_never_rescue_unavailable_original_or_duplicate_catalog(self):
        current = scope()
        candidate = row(current, "gpt-6-luna")
        for rows in (
            [candidate],
            [row(current, "gpt-6.1-sol", available=False), candidate],
            [row(current, "gpt-6.1-sol"), candidate, candidate],
        ):
            self.assertEqual(self.choose(current, "gpt-6.1-sol", rows), ("gpt-6.1-sol", "high"))

    def test_only_exact_lightweight_tasks_and_no_same_model_effort_change(self):
        current = scope()
        rows = [row(current, model) for model in TOKEN_PRICES_PER_MILLION]
        for task in ("paper_eli5", "paper_preview_markdown", "text_conversion"):
            self.assertEqual(
                self.choose(current, "gpt-6.1-sol", rows, task=task),
                ("gpt-6-luna", "medium"),
            )
        for task in (
            "supervisor",
            "skeptic",
            "investigator",
            "score",
            "proposal",
            "preview",
            "compiler",
            "curation",
            "research_qa",
            "paper",
            "title",
            "summary",
            "",
        ):
            self.assertEqual(
                self.choose(current, "gpt-6.1-sol", rows, task=task),
                ("gpt-6.1-sol", "high"),
            )
        self.assertEqual(
            self.choose(current, "gpt-6-luna", rows, effort="low"), ("gpt-6-luna", "low")
        )

    def test_actual_pmt_preserves_provider_and_sponsorship(self):
        current = scope()
        rows = tuple(row(current, model) for model in TOKEN_PRICES_PER_MILLION)
        for sponsored in (False, True):
            primary = PMT("openai", "gpt-6.1-sol", "high", sponsored)
            actual = derive_auxiliary_pmt(
                primary,
                "paper_eli5",
                scope=current,
                models=rows,
                require_streaming=True,
            )
            self.assertEqual(actual, PMT("openai", "gpt-6-luna", "medium", sponsored))
            self.assertEqual(format_pmt(actual), "ChatGPT:Luna:Medium")
            self.assertEqual(format_pmt(primary), "ChatGPT:Sol:High")
            self.assertEqual(primary.model, "gpt-6.1-sol")
            self.assertEqual(primary.thinking, "high")
            unchanged = derive_auxiliary_pmt(
                primary,
                "supervisor",
                scope=current,
                models=rows,
                require_streaming=True,
            )
            self.assertIs(unchanged, primary)

    def test_actual_vertex_pmt_format_and_no_scope_escape(self):
        current = scope("vertex")
        primary = PMT("vertex", "gemini-4-argon", "high")
        rows = (
            row(current, primary.model),
            row(current, "gemini-4-neon"),
            row(replace(current, billing_project="foreign"), "gemini-3.5-flash"),
        )
        actual = derive_auxiliary_pmt(
            primary,
            "text_conversion",
            scope=current,
            models=rows,
            require_streaming=False,
        )
        self.assertEqual(actual, PMT("vertex", "gemini-4-neon", "medium"))
        self.assertEqual(format_pmt(actual), "Gemini:Neon:Medium")
        self.assertIsNone(format_pmt(PMT("vertex", "unknown", "high")))

# BLUE replacement /61: isolated connector write verification
