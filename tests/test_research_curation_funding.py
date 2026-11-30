"""Auxiliary funding portability and hosted settlement regression tests."""

import ast
import unittest
from copy import deepcopy
from dataclasses import FrozenInstanceError, fields
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from sigma import research_curation_funding as funding
from sigma import research_sessions as sessions
from sigma.projects import ProjectError
from sigma.research_curation_port import CurationPort, WaveQuote
from sigma.research_curation_transport import liability

PRICES = {"input": 0.1, "cache_write": 0.125, "output": 0.5}


def record(source="sponsored_chatgpt"):
    return {
        "id": "session",
        "status": "paused",
        "mode": "chatgpt",
        "model": "gpt-6-luna",
        "reasoning_effort": "low",
        "identity_hash": "original",
        "funding_source": source,
        "cloud_sponsored": source == "sponsored_chatgpt",
        "cost_status": "available",
        "estimated_cost_usd": 0.1,
        "estimated_cost_reserved_usd": 0.0,
        "tokens_reserved": 0,
        "calls_used": 2,
        "steps": [],
        "events": [],
        "hard_budget_ledger": None,
    }


def attempt(source="sponsored_chatgpt", *, hosted=True, metered=True):
    return {
        "request_id": "aux",
        "funding_provenance": source,
        "funding_identity_hash": "original",
        "provider_mode": "chatgpt",
        "hosted": hosted,
        "metered_cost": metered,
        "status": "running",
        "attempt_status": "dispatched_unknown",
        "model": "gpt-6-luna",
    }


class FundingPortabilityTests(unittest.TestCase):
    def test_curation_port_is_frozen_and_rejects_invalid_capabilities(self):
        callbacks: dict[str, Any] = {field.name: Mock() for field in fields(CurationPort)}
        port = CurationPort(**callbacks)
        with self.assertRaises(FrozenInstanceError):
            setattr(port, "now", Mock())  # noqa: B010 - exercise frozen dataclass at runtime
        with self.assertRaises(TypeError):
            CurationPort(**{**callbacks, "read": None})
        with self.assertRaises(ValueError):
            WaveQuote(b"fixture", 1024, 1, 0.02, 0.02)

    def test_curation_dependency_direction(self):
        root = Path(__file__).resolve().parents[1] / "src/sigma"
        for module in (
            "research_curation_port",
            "research_curation_service",
            "research_curation_funding",
            "research_curation_requests",
            "research_curation_transport",
        ):
            with self.subTest(module=module):
                for node in ast.walk(ast.parse((root / f"{module}.py").read_text())):
                    if isinstance(node, ast.ImportFrom):
                        self.assertNotIn("research_sessions", node.module or "")
                        self.assertNotIn("research_sessions", [alias.name for alias in node.names])
                    elif isinstance(node, ast.Import):
                        self.assertFalse(
                            any("research_sessions" in alias.name for alias in node.names)
                        )

    def test_headroom_preview_detaches_ledger_and_rejects_invalid_quote(self):
        from sigma.research_budget import new_ledger

        saved = record()
        saved["call_limit"] = 8
        saved["hard_budget_ledger"] = new_ledger(
            call_limit=8,
            input_token_limit=100_000,
            output_tokens_per_call=1024,
            cost_limit_usd=1,
            input_price_per_million=1,
            output_price_per_million=2,
        )
        original = deepcopy(saved)
        snapshot = funding.FundingHeadroom.capture(saved, active_count=1)
        quote = liability(
            7,
            requested_output_bound=1024,
            provider_output_bound=1024,
            mode="api_key",
            prices=PRICES,
        )
        funding.check_headroom(
            snapshot,
            encoded=b"fixture",
            call_id="aux",
            quote=quote,
            hosted=False,
            wave_quote=lambda index, estimated: WaveQuote(b"role", 1024, 9220, 0.02, 0.02),
        )
        self.assertEqual(saved, original)
        with self.assertRaises(TypeError):
            funding.check_headroom(
                snapshot,
                encoded=b"fixture",
                call_id="aux",
                quote=quote,
                hosted=False,
                wave_quote=Mock(return_value=None),
            )
        self.assertEqual(saved, original)
        with self.assertRaises(ValueError):
            funding.FundingHeadroom.capture(saved, active_count=-1)
        with self.assertRaises(ValueError):
            funding.check_headroom(
                snapshot,
                encoded=b"fixture",
                call_id="aux",
                quote=quote,
                hosted=False,
                wave_quote=lambda index, estimated: WaveQuote(b"role", 1024, 8197, 0.02, 0.02),
            )
        self.assertEqual(saved, original)

    def test_sponsor_to_personal_to_sponsor_keeps_original_unknown_charge(self):
        saved = record()
        auxiliary = attempt()
        quote = liability(
            3000,
            requested_output_bound=1024,
            provider_output_bound=128000,
            mode="chatgpt",
            prices=PRICES,
        )
        funding.reserve_local(saved, auxiliary, b"fixture", quote)
        funding.retain_unknown(saved, auxiliary, now=lambda: "fixture-time")
        personal = {
            "mode": "chatgpt",
            "identity": "personal-account",
            "transport": "personal_worker",
        }
        sponsor = {"mode": "chatgpt", "identity": "sponsored-account"}
        config = {"model": "gpt-6-luna", "reasoning_effort": "low"}
        with (
            patch.object(sessions.cloud_research, "billing_enabled", return_value=True),
            patch.object(
                sessions.cloud_research, "preserve_sponsored_history_on_connection_change"
            ) as preserve,
            patch.object(sessions, "_event"),
        ):
            sessions._rebind_provider_transport(saved, personal, config)
            preserve.assert_called_once_with("session", ["aux"])
            self.assertEqual(saved["funding_source"], "personal_chatgpt")
            self.assertEqual(saved["estimated_cost_reserved_usd"], 0.0)
            self.assertAlmostEqual(saved["estimated_cost_usd"], 0.1 + quote.cost_hold)
            self.assertEqual(saved["historical_sponsor_tokens_held"], quote.token_hold)
            self.assertEqual(auxiliary["funding_provenance"], "sponsored_chatgpt")
            self.assertEqual(auxiliary["funding_retirement"], "sponsored_chatgpt_preserved")
            self.assertEqual(auxiliary["attempt_status"], "unknown")
            immutable = deepcopy(auxiliary)
            sessions._rebind_provider_transport(saved, sponsor, config)
            self.assertEqual(saved["funding_source"], "sponsored_chatgpt")
            self.assertEqual(auxiliary, immutable)
            preserve.assert_called_once()

    def test_settlement_does_not_use_new_session_payer_or_model(self):
        saved = record()
        auxiliary = attempt()
        quote = liability(
            3000,
            requested_output_bound=1024,
            provider_output_bound=128000,
            mode="chatgpt",
            prices=PRICES,
        )
        funding.reserve_local(saved, auxiliary, b"fixture", quote)
        usage: dict[str, int | None] = {
            "input_tokens": 120,
            "output_tokens": 80,
            "cached_input_tokens": 20,
        }
        with patch.object(funding.cloud_research, "settle_call") as settle:
            self.assertTrue(
                funding.settle(
                    saved,
                    auxiliary,
                    usage=usage,
                    rejected=False,
                    prices=PRICES,
                    now=lambda: "fixture-time",
                    estimate_cost=sessions._estimate_cost,
                )
            )
            settle.assert_called_once()
            self.assertEqual(settle.call_args.args, ("session", "aux"))
            self.assertEqual(settle.call_args.kwargs["input_tokens"], 120)
        self.assertEqual(auxiliary["funding_provenance"], "sponsored_chatgpt")
        self.assertEqual(auxiliary["funding_identity_hash"], "original")
        self.assertEqual(saved["estimated_cost_reserved_usd"], 0)
        self.assertEqual(saved["tokens_reserved"], 0)
        self.assertGreater(auxiliary["estimated_cost_usd"], 0)

    def test_unknown_paid_attempt_without_original_reservation_cannot_rebind(self):
        saved = record()
        auxiliary = attempt()
        auxiliary["attempt_status"] = "unknown"
        saved["obligation_curation_attempts"] = [auxiliary]
        with self.assertRaises(ProjectError):
            sessions._validate_provider_transport_change(
                saved, next_model="gpt-6-luna", next_mode="chatgpt", next_sponsored=False
            )


if __name__ == "__main__":
    unittest.main()
