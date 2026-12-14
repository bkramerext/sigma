"""Focused contract tests for paper-native auxiliary claim handoff."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

from sigma.paper_native_attempt import claim_native_paper_attempt
from sigma.projects import ProjectError


class PaperNativeAttemptTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.job = SimpleNamespace(
            job_id="job-1",
            owner="owner",
            workspace_id="workspace",
            project_id="project",
            locator="/project",
            operation_id="a" * 32,
            kind="paper",
        )
        self.budget = SimpleNamespace(auxiliary_budget=lambda: (10, 1000, "metered", 1))
        self.selected = SimpleNamespace(model="gpt-test", effort="high", kind="chatgpt")
        self.attempt = SimpleNamespace(
            job_id="job-1",
            call_id="call-1",
            native_auxiliary_claim=object(),
            native_funding="personal",
            dispatched=False,
            settled=False,
        )
        self.authority = SimpleNamespace(
            selected=self.selected,
            project_id="project",
            path="/project",
            execution=SimpleNamespace(kind="paper", run_id="a" * 32),
            registration=SimpleNamespace(funding_for=lambda selected: "personal"),
        )
        self.authority.claim_auxiliary_attempt = AsyncMock(return_value=self.attempt)
        self.context = {"identity": "credential", "mode": "chatgpt"}
        self.payload = {
            "model": "gpt-test",
            "reasoning": {"effort": "high"},
            "stream": True,
        }

    async def test_claim_uses_exact_job_budget_and_payload(self):
        result = await claim_native_paper_attempt(
            cast(Any, self.authority),
            self.context,
            cast(Any, self.job),
            cast(Any, self.budget),
            self.payload,
            12000,
        )
        self.assertIs(result, self.attempt)
        self.authority.claim_auxiliary_attempt.assert_awaited_once_with(
            self.context, self.job, self.budget, self.payload, 12000
        )

    async def test_missing_claim_port_fails_closed(self):
        del self.authority.claim_auxiliary_attempt
        with self.assertRaisesRegex(ProjectError, "claim is unavailable"):
            await claim_native_paper_attempt(
                cast(Any, self.authority),
                self.context,
                cast(Any, self.job),
                cast(Any, self.budget),
                self.payload,
                12000,
            )

    async def test_wrong_job_or_budget_identity_fails_before_claim(self):
        self.job.operation_id = "b" * 32
        with self.assertRaisesRegex(ProjectError, "authority changed"):
            await claim_native_paper_attempt(
                cast(Any, self.authority),
                self.context,
                cast(Any, self.job),
                cast(Any, self.budget),
                self.payload,
                12000,
            )
        self.authority.claim_auxiliary_attempt.assert_not_awaited()

    async def test_invalid_receipt_identity_fails_closed(self):
        self.attempt.native_auxiliary_claim = None
        with self.assertRaisesRegex(ProjectError, "receipt authority is invalid"):
            await claim_native_paper_attempt(
                cast(Any, self.authority),
                self.context,
                cast(Any, self.job),
                cast(Any, self.budget),
                self.payload,
                12000,
            )


if __name__ == "__main__":
    unittest.main()
