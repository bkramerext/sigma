"""Auxiliary funding portability and hosted settlement regression tests."""

import ast
import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import FrozenInstanceError, fields
from hashlib import sha256
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import httpx

from sigma import research_curation_funding as funding
from sigma import research_curation_service as service
from sigma import research_sessions as sessions
from sigma.projects import ProjectError
from sigma.research_budget import BudgetExceeded, new_ledger, reserve_before_dispatch, totals
from sigma.research_curation_port import CurationPort, WaveQuote, bounded_arm_cap, bounded_wire_cap
from sigma.research_curation_transport import liability
from sigma.research_evidence_catalog import EvidenceContext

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


class BoundedCurationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_service_enforces_exact_wire_and_recovers_unknown(self):
        for scenario in (
            "valid",
            "timeout",
            "overrun",
            "oversized",
            "missing_ledger",
            "foreign_model",
            "missing_validator",
            "missing_wire_validator",
            "wire_validator_denied",
            "sibling_fence",
            "changed_marker",
            "changed_digest",
            "missing_reservation",
        ):
            with self.subTest(scenario=scenario):
                await self._run_bounded_case(scenario)

    async def _run_bounded_case(self, scenario):
        real_client = httpx.AsyncClient
        saved = record("api_key")
        saved.update(
            status="running",
            mode="api_key",
            identity_hash=sha256(b"fixture-account").hexdigest(),
            matched_arm_admission={"version": "rq-bounded-arm-v1"},
            strategy_runs=[{"strategy_id": "s", "status": "running", "cycle": 1}],
            call_limit=12,
            problem="Fixture objective",
            obligation_attention={
                "version": "attention-v2",
                "model_curation_enabled": True,
                "model": "gpt-6-luna",
                "effort": "low",
                "active_limit": 2,
                "request_policy": {
                    "enabled": True,
                    "minimum_changed_rows": 1,
                    "output_token_bound": 1024,
                },
            },
        )
        hard = new_ledger(
            call_limit=12,
            input_token_limit=100_000,
            output_tokens_per_call=1024,
            cost_limit_usd=1,
            input_price_per_million=1,
            output_price_per_million=2,
            strict_output_cap=True,
        )
        # Actual strict ledger; RED owns positive registry admission.
        # The injected test validators exercise only this service boundary.
        saved["hard_budget_ledger"] = hard
        if scenario == "oversized":
            saved["obligation_attention"]["request_policy"]["output_token_bound"] = 2048
        elif scenario == "missing_ledger":
            hard.pop("strict_output_cap")
        elif scenario == "foreign_model":
            saved["obligation_attention"]["model"] = "gpt-6-astra"
        context = EvidenceContext({})
        context.obligation_curation_ledger = [
            {
                "obligation_id": f"o{i}",
                "text": f"Check fixture condition {i}",
                "status": "unresolved",
                "text_complete": True,
            }
            for i in range(8)
        ]
        credential = {
            "mode": "api_key",
            "status": "connected",
            "identity": "fixture-account",
            "token": "fixture-token",
        }
        requests = []

        def read(path, identifier):
            return deepcopy(saved)

        def save(path, value):
            saved.clear()
            saved.update(deepcopy(value))

        @asynccontextmanager
        async def gate(identifier):
            yield

        def serialize(payload):
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()

        async def handler(request):
            requests.append(request.content)
            body = json.loads(request.content)
            attempt = saved["obligation_curation_attempts"][0]
            self.assertEqual(attempt["attempt_status"], "dispatched_unknown")
            self.assertEqual(body["max_output_tokens"], 1024)
            self.assertEqual(attempt["request_output_cap"], 1024)
            self.assertEqual(attempt["request_body_sha256"], sha256(request.content).hexdigest())
            entry = saved["hard_budget_ledger"]["calls"][0]
            self.assertEqual(entry["output_token_reservation"], 1024)
            self.assertEqual(entry["request_body_bytes"], len(request.content))
            self.assertEqual(entry["request_body_sha256"], sha256(request.content).hexdigest())
            if scenario == "timeout":
                raise httpx.ReadTimeout("fixture unknown", request=request)
            result = {
                "base_revision": json.loads(body["input"])["base_revision"],
                "groups": [],
                "attention": [],
            }
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "usage": {
                        "input_tokens": 20,
                        "output_tokens": 1025 if scenario == "overrun" else 10,
                    },
                    "output": [{"content": [{"type": "output_text", "text": json.dumps(result)}]}],
                },
            )

        auth_calls = 0

        async def auth():
            nonlocal auth_calls
            auth_calls += 1
            if auth_calls == 2:
                if scenario == "changed_marker":
                    saved["matched_arm_admission"]["fixture_revision"] = "changed"
                elif scenario == "changed_digest":
                    saved["obligation_curation_attempts"][0]["request_body_sha256"] = "wrong"
                elif scenario == "missing_reservation":
                    saved["hard_budget_ledger"]["calls"].clear()
                elif scenario == "sibling_fence":
                    ledger = saved["hard_budget_ledger"]
                    ledger["strict_integrity_error"] = "sibling fixture fence"
                    ledger["blocked_reason"] = ledger["strict_integrity_error"]
            return credential

        def fixture_validate_arm(value, path):
            return deepcopy(value["matched_arm_admission"])

        def fixture_validate_wire(value, identifier, wire, cap):
            if scenario == "wire_validator_denied":
                raise ProjectError("fixture wire denied")
            entry = value["hard_budget_ledger"]["calls"][0]
            self.assertEqual(entry["call_id"], identifier)
            self.assertEqual(entry["request_body_sha256"], sha256(wire).hexdigest())
            self.assertEqual(entry["output_token_reservation"], cap)

        port = CurationPort(
            read=read,
            save=save,
            auth=auth,
            gate=gate,
            context=lambda *args: context,
            request_payload=lambda *args: {"max_output_tokens": 1024},
            serialize=serialize,
            guard=Mock(),
            funding_source=lambda _: "api_key",
            stop_requested=lambda *args: False,
            timeout=lambda _: 60.0,
            model_prices=lambda _: PRICES,
            output_ceiling=lambda _: 128000,
            now=lambda: "fixture-time",
            usage=sessions._usage,
            estimate_cost=lambda *args: 0.001,
            reserve_cost=lambda *args: 0.02,
            refresh_accounting=Mock(),
            validate_arm=None if scenario == "missing_validator" else fixture_validate_arm,
            validate_arm_credential=Mock(),
            validate_arm_wire=(
                None if scenario == "missing_wire_validator" else fixture_validate_wire
            ),
        )
        with (
            patch.object(service.cloud_research, "billing_enabled", return_value=False),
            patch.object(service.cloud_workspaces, "enabled", return_value=False),
            patch.object(service, "models", new=AsyncMock()) as discovery,
            patch(
                "sigma.research_curation_transport.httpx.AsyncClient",
                side_effect=lambda **kwargs: real_client(
                    transport=httpx.MockTransport(handler), **kwargs
                ),
            ),
        ):
            await service.service_optional_curation(
                "fixture", "session", "s", 2, asyncio.Lock(), port=port
            )
            discovery.assert_not_awaited()
        if scenario in ("valid", "timeout", "overrun"):
            self.assertEqual(len(requests), 1)
            attempt = saved["obligation_curation_attempts"][0]
            self.assertEqual(
                attempt["attempt_status"], "unknown" if scenario == "timeout" else "settled"
            )
            if scenario == "overrun":
                hard = saved["hard_budget_ledger"]
                self.assertEqual(hard["calls"][0]["status"], "settled")
                self.assertEqual(hard["calls"][0]["output_tokens"], 1025)
                self.assertAlmostEqual(hard["calls"][0]["cost_bound_usd"], 0.00207)
                self.assertEqual(hard["blocked_reason"], hard["strict_integrity_error"])
                self.assertEqual(saved["tokens_reserved"], 0)
                self.assertNotIn("delta", attempt)
                before = deepcopy(saved)
                service.recover_interrupted_curation(saved, now=port.now)
                self.assertEqual(saved, before)
                with self.assertRaises(BudgetExceeded):
                    reserve_before_dispatch(hard, call_id="no-replay", request_body=b"{}")
            if scenario == "timeout":
                self.assertTrue(saved["hard_budget_ledger"]["blocked_reason"])
                before = deepcopy(saved)
                service.recover_interrupted_curation(saved, now=port.now)
                self.assertEqual(saved, before)
        elif scenario in ("changed_marker", "wire_validator_denied", "sibling_fence"):
            self.assertEqual(requests, [])
            self.assertEqual(
                saved["obligation_curation_attempts"][0]["attempt_status"], "not_dispatched"
            )
            self.assertEqual(saved["hard_budget_ledger"]["calls"], [])
            if scenario == "sibling_fence":
                self.assertEqual(
                    saved["hard_budget_ledger"]["blocked_reason"], "sibling fixture fence"
                )
        elif scenario in ("changed_digest", "missing_reservation"):
            self.assertEqual(requests, [])
            self.assertTrue(saved["hard_budget_ledger"]["strict_integrity_error"])
            self.assertNotIn("delta", saved["obligation_curation_attempts"][0])
            self.assertGreater(saved["tokens_reserved"], 0)
        else:
            self.assertEqual(requests, [])
            self.assertFalse(saved.get("obligation_curation_attempts"))
            self.assertEqual(saved["hard_budget_ledger"]["calls"], [])

    def test_bounded_wire_rejects_missing_invalid_and_mismatched_caps(self):
        for value in (None, True, 0, 1025):
            payload = {"max_output_tokens": value}
            with self.subTest(value=value), self.assertRaises(BudgetExceeded):
                bounded_wire_cap(payload, json.dumps(payload).encode(), ceiling=1024)
        with self.assertRaises(BudgetExceeded):
            bounded_wire_cap({"max_output_tokens": 1024}, b"{}", ceiling=1024)
        with self.assertRaises(BudgetExceeded):
            bounded_arm_cap({"matched_arm_admission": None})
        with self.assertRaises(BudgetExceeded):
            bounded_arm_cap({"hard_budget_ledger": {"strict_output_cap": True}})

    def test_known_integrity_failure_reconciles_settled_charge(self):
        saved = record("api_key")
        hard = new_ledger(
            call_limit=8,
            input_token_limit=100_000,
            output_tokens_per_call=1024,
            total_output_token_limit=4096,
            cost_limit_usd=1,
            input_price_per_million=1,
            output_price_per_million=2,
            strict_output_cap=True,
        )
        saved["hard_budget_ledger"] = hard
        auxiliary = attempt("api_key", hosted=False)
        sibling = {**auxiliary, "request_id": "sibling"}
        quote = liability(
            7,
            requested_output_bound=1024,
            provider_output_bound=1024,
            mode="api_key",
            prices=PRICES,
        )
        funding.reserve_local(saved, auxiliary, b"fixture", quote)
        funding.reserve_local(saved, sibling, b"fixture", quote)
        usage: dict[str, int | None] = {
            "input_tokens": 20,
            "output_tokens": 1025,
            "cached_input_tokens": 0,
        }
        accepted = funding.settle(
            saved,
            auxiliary,
            usage=usage,
            rejected=False,
            prices=PRICES,
            now=lambda: "fixture-time",
            estimate_cost=lambda *args: 0.00207,
        )
        self.assertFalse(accepted)
        self.assertEqual(auxiliary["attempt_status"], "settled")
        self.assertEqual(auxiliary["token_usage"], usage)
        self.assertEqual(saved["tokens_reserved"], quote.token_hold)
        self.assertEqual(hard["calls"][0]["output_tokens"], 1025)
        self.assertAlmostEqual(hard["calls"][0]["cost_bound_usd"], 0.00207)
        integrity = hard["strict_integrity_error"]
        self.assertEqual(hard["blocked_reason"], integrity)
        self.assertNotIn("delta", auxiliary)
        charged = deepcopy(hard["calls"][0])
        service.recover_interrupted_curation(saved, now=lambda: "fixture-time")
        self.assertEqual(sibling["attempt_status"], "unknown")
        self.assertEqual(hard["calls"][1]["status"], "unknown")
        self.assertEqual(hard["calls"][0], charged)
        self.assertEqual(hard["blocked_reason"], integrity)
        self.assertEqual(totals(hard)["output_tokens_used_or_reserved"], 2049)
        checkpoint = deepcopy(saved)
        service.recover_interrupted_curation(saved, now=lambda: "fixture-time")
        self.assertEqual(saved, checkpoint)
        self.assertFalse(
            funding.settle(
                saved,
                auxiliary,
                usage=usage,
                rejected=False,
                prices=PRICES,
                now=lambda: "fixture-time",
                estimate_cost=lambda *args: 0.00207,
            )
        )
        self.assertEqual(saved, checkpoint)
        with self.assertRaises(BudgetExceeded):
            reserve_before_dispatch(hard, call_id="no-replay", request_body=b"{}")
        self.assertEqual(saved, checkpoint)


if __name__ == "__main__":
    unittest.main()
