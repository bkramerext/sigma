"""Registered curation consumer through real funded claims; no provider network."""

import json
import unittest
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch

import httpx
import test_provider_research_auxiliary_registration_1340 as auxiliary_fixture
from test_research_curation_requests import ledger

from sigma import cloud_research, projects
from sigma import research_admitted_curation as service
from sigma import research_sessions as rs
from sigma.inference_adapter import Limits, dispatch_openai
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.research_curation_requests import restore_delta
from sigma.research_evidence_catalog import EvidenceContext
from sigma.research_obligation_attention import ATTENTION_V2


class RegisteredCurationTests(unittest.IsolatedAsyncioTestCase):
    view: projects.ProjectView
    run_id: str
    registration: ProviderRegistration
    browser: BrowserAuthority
    owner: str

    asyncSetUp = auxiliary_fixture.RegisteredAuxiliaryTests.asyncSetUp
    select = auxiliary_fixture.RegisteredAuxiliaryTests.select
    _prepare = auxiliary_fixture.RegisteredAuxiliaryTests._prepare

    async def test_closed_curation_receipt_controls_replay(self):
        budget, jobs, record = await self._prepare(
            ExecutionBudget(8, 10000000, Decimal(100), "metered", Limits(10, 64000, 64000, 1024))
        )
        path = self.view.path
        rows = ledger()
        record.update(
            status="running",
            session_number=1,
            calls_used=0,
            call_limit=8,
            cycle_limit=4,
            steps=[],
            artifacts=[],
            strategy_runs=[{"strategy_id": "s", "cycle": 1, "status": "running"}],
            obligation_attention={
                "version": ATTENTION_V2,
                "active_limit": 5,
                "model_curation_enabled": True,
                "request_policy": {"enabled": True, "minimum_changed_rows": 2},
            },
        )
        rs._save(path, record)
        context = EvidenceContext({})
        context.obligation_curation_ledger = rows
        sends = []

        async def handler(request):
            body = json.loads(request.content)
            task = json.loads(body["input"])
            saved = rs._read(path, self.run_id)
            attempt = saved["obligation_curation_attempts"][0]
            self.assertEqual(attempt["attempt_status"], "registered_pending")
            self.assertEqual(task["base_revision"], attempt["plan"]["base_revision"])
            with cloud_research._transaction() as db:
                claim = db.execute(
                    "SELECT state FROM provider_attempts_v1 WHERE attempt_id=?",
                    (attempt["admitted_attempt_id"],),
                ).fetchone()
                self.assertEqual(tuple(claim), ("intent",))
            sends.append(request)
            result = {
                "base_revision": task["base_revision"],
                "groups": [],
                "attention": [
                    {
                        "operation": "prioritize",
                        "obligation_id": "o00",
                        "exact_text": rows[0]["text"],
                        "rationale": "Focus on a feasible discriminating test.",
                    }
                ],
            }
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "model": "gpt-6.1-sol",
                    "output": [
                        {
                            "type": "message",
                            "content": [{"type": "output_text", "text": json.dumps(result)}],
                        }
                    ],
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 10,
                        "input_tokens_details": {"cached_tokens": 0},
                        "output_tokens_details": {"reasoning_tokens": 0},
                    },
                },
            )

        async def adapter(prepared, **kwargs):
            return await dispatch_openai(prepared, **kwargs, transport=httpx.MockTransport(handler))

        state_lock = rs._session_state_lock(self.run_id)
        with (
            patch.object(rs, "_portfolio_context", return_value=context),
            patch("sigma.research_auxiliary_ingress.dispatch_openai", side_effect=adapter),
            patch.object(rs, "auth_context", side_effect=AssertionError("Legacy auth")),
        ):
            wrong = self.registration.research_jobs(
                self.browser, budget=replace(budget, call_limit=7)
            )
            self.assertFalse(wrong.auxiliary_headroom(path, record, required_calls=3))
            await service.service_registered_curation(
                path, self.run_id, "s", 2, state_lock, jobs=wrong
            )
            self.assertEqual(sends, [])
            self.assertFalse(rs._read(path, self.run_id).get("obligation_curation_attempts"))
            self.assertTrue(jobs.auxiliary_headroom(path, record, required_calls=3))
            async with service.registered_curation_scope(
                path, self.run_id, "s", "investigator", 2, state_lock, jobs=jobs
            ):
                saved = rs._read(path, self.run_id)
                attempt = saved["obligation_curation_attempts"][0]
                self.assertTrue(service.verified_for_role(saved, attempt))
                self.assertEqual(attempt["attempt_status"], "settled")
                self.assertEqual(saved["calls_used"], 1)
                _, prioritized, _ = restore_delta(
                    rows, attempt, active_limit=5, policy_version=ATTENTION_V2
                )
                self.assertEqual(prioritized, {"o00"})
                service.require_current_curation_proof(saved)
            self.assertFalse(service.verified_for_role(saved, attempt))
            self.assertEqual(len(sends), 1)
            with cloud_research._transaction() as db:
                db.execute(
                    "UPDATE provider_attempts_v1 SET conflict=1 WHERE attempt_id=?",
                    (attempt["admitted_attempt_id"],),
                )
            async with service.registered_curation_scope(
                path, self.run_id, "s", "investigator", 2, state_lock, jobs=jobs
            ):
                self.assertFalse(service.verified_for_role(saved, attempt))
            self.assertEqual(len(sends), 1)
            self.assertEqual(rs._read(path, self.run_id)["obligation_curation_attempts"], [attempt])
            attempt["result_sha256"] = "a" * 64
            with self.assertRaisesRegex(projects.ProjectError, "Closed admitted curation"):
                rs._save(path, saved)
        jobs.finish(path, {**record, "status": "interrupted"})

    def test_recovery_retains_uncertain_attempt(self):
        record = {
            "obligation_curation_attempts": [
                {
                    "status": "running",
                    "attempt_status": "registered_pending",
                    "request_id": "task",
                    "admitted_attempt_id": "attempt",
                }
            ],
            "calls_used": 1,
        }
        self.assertTrue(service.recover_registered_curation(record))
        self.assertEqual(record["calls_used"], 1)
        attempt = record["obligation_curation_attempts"][0]
        self.assertEqual(attempt["attempt_status"], "registered_unknown")
        self.assertFalse(service.recover_registered_curation(record))


if __name__ == "__main__":
    unittest.main()
