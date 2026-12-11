"""Detached direct Personal native acceptance; no registered router activation."""

import json
import time
import unittest
from dataclasses import replace
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

import httpx
import test_provider_sponsored_route_1340 as sponsored_fixture

from sigma import (
    ai_store,
    chatgpt_auth,
    cloud_personal,
    cloud_research,
    cloud_workspaces,
    projects,
    research_role_ingress,
)
from sigma.inference_adapter import Limits, dispatch_openai, prepare_openai
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_openai_authority import OpenAIAttemptAuthority, context_scope
from sigma.provider_project_fence import execution_locator, project_admission_fence
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_resolver import AttemptRequest, binding_for, reviewed_policy
from sigma.provider_router import SelectedProvider


class DirectPersonalAcceptance(unittest.IsolatedAsyncioTestCase):
    view: projects.ProjectView
    browser: BrowserAuthority
    owner: str
    run_id: str
    registration: ProviderRegistration
    request: AttemptRequest

    asyncSetUp = sponsored_fixture.SponsoredRouteTests.asyncSetUp

    async def test_bounded_personal_claim_settlement_and_revocation(self):
        workspace = cloud_workspaces.current()
        assert workspace is not None
        directory = ai_store.personal_directory_for_subject(self.owner)
        async with ai_store.transaction_at(directory) as state:
            state["mode"] = "chatgpt"
            state["active"] = "fixture-account"
            state["accounts"]["fixture-account"] = {
                "access_token": "fixture-personal-token",
                "expires_at": time.time() + 3600,
                "scopes": sorted(chatgpt_auth.PLAN_SCOPES),
                "email": "fixture@example.invalid",
            }
        context = await cloud_personal.auth_context(workspace.subject_hash)
        scope = context_scope(self.browser, "chatgpt", context)
        selected = SelectedProvider(
            scope.connection_id, "chatgpt", "openai", "gpt-6.1-sol", "high", scope, "1", "1"
        )
        budget = ExecutionBudget(4, 100000, Decimal("0.25"), "metered", Limits(5, 4096, 8192, 50))
        request = replace(
            self.request,
            call_limit=budget.call_limit,
            token_limit=budget.token_limit,
            cost_limit=budget.cost_limit,
            cost_scope=budget.cost_scope,
        )
        jobs = self.registration.research_jobs(self.browser, budget=budget, funding="personal")
        record = {
            "id": self.run_id,
            "project_id": self.view.project.id,
            "project_path": self.view.path,
            "idempotency_key": "direct-personal-fixture",
            "inference_admission_version": research_role_ingress.VERSION,
            "status": "interrupted",
        }
        with cloud_research._transaction() as db:
            db.execute("DELETE FROM jobs WHERE session_id=?", (self.run_id,))
        self.assertTrue(jobs.prepare_and_claim(self.view.path, record, 1))
        execution = request.execution
        assert execution is not None
        locator = execution_locator(self.browser, self.view.path)

        def project_fence():
            return project_admission_fence(
                self.browser, self.view.project.id, self.view.path, execution, locator
            )

        # Synthetic verifier only, scoped to this fixture's exact credential and cap.
        # No production proof or entitlement is created by this test.
        proof_current = True

        def verify_bound(binding, output):
            return (
                proof_current
                and binding.owner == self.owner
                and binding.project == self.view.project.id
                and binding.connection_id == scope.connection_id
                and binding.authorization_generation == scope.authorization_generation
                and binding.model == selected.model
                and binding.effort == selected.effort
                and 0 < output <= budget.limits.output_tokens
            )

        authority = OpenAIAttemptAuthority(
            self.browser,
            lambda wire, principal: replace(
                reviewed_policy(self.browser, request, wire, principal),
                project_relpath=locator,
                job_kind="research",
            ),
            project_fence=project_fence,
            personal_bound_verifier=verify_bound,
        )
        payload = {
            "model": selected.model,
            "store": False,
            "stream": True,
            "reasoning": {"effort": selected.effort},
            "max_output_tokens": 50,
            "input": [{"role": "user", "content": "Fixture"}],
        }
        binding = binding_for(self.browser, selected, replace(request, attempt_id=uuid4().hex))
        prepared = prepare_openai(binding, payload, budget.limits)
        sends: list[httpx.Request] = []

        async def handler(native: httpx.Request):
            sends.append(native)
            self.assertEqual(str(native.url), "https://api.openai.com/v1/responses")
            self.assertEqual(native.headers["Authorization"], "Bearer fixture-personal-token")
            self.assertEqual(native.content, prepared.admission.body)
            with cloud_research._transaction() as db:
                row = db.execute(
                    "SELECT state,funding,held_units FROM provider_attempts_v1"
                ).fetchone()
                self.assertEqual(tuple(row), ("intent", "personal", None))
            response = {
                "id": "resp_fixture",
                "status": "completed",
                "model": selected.model,
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": "accepted"}]}
                ],
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 10,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
            }
            events = [
                {
                    "type": "response.created",
                    "sequence_number": 0,
                    "response": {"id": "resp_fixture"},
                },
                {"type": "response.completed", "sequence_number": 1, "response": response},
            ]
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content="".join("data: " + json.dumps(event) + "\n\n" for event in events).encode(),
            )

        with patch("sigma.model_dispatch.private_response_if_selected", side_effect=AssertionError):
            result = await dispatch_openai(
                prepared,
                limits=budget.limits,
                authority=authority,
                transport=httpx.MockTransport(handler),
            )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(sends), 1)
        stale = binding_for(self.browser, selected, replace(request, attempt_id=uuid4().hex))
        lease = await authority.resolve(stale)
        stale_wire = prepare_openai(stale, payload, budget.limits).admission
        proof_current = False
        with self.assertRaisesRegex(projects.ProjectError, "output-bound evidence"):
            await authority.before_dispatch(stale_wire, lease, "expired-proof")
        proof_current = True
        malformed = prepare_openai(
            stale, {**payload, "text": {"format": {"type": "unsupported"}}}, budget.limits
        ).admission
        with self.assertRaisesRegex(projects.ProjectError, "Invalid bounded Personal request"):
            await authority.before_dispatch(malformed, lease, "malformed-format")
        with self.assertRaisesRegex(projects.ProjectError, "Invalid bounded Personal request"):
            await authority.before_dispatch(
                replace(stale_wire, output_limit=49), lease, "mismatched-cap"
            )
        lock = directory / "credentials.lock"
        lock.chmod(0o644)
        try:
            with self.assertRaisesRegex(projects.ProjectError, "owned 0700 directory/0600 files"):
                await authority.before_dispatch(stale_wire, lease, "unsafe-store")
        finally:
            lock.chmod(0o600)
        async with ai_store.transaction_at(directory) as state:
            state["accounts"]["fixture-account"].pop("access_token")
        with self.assertRaises(projects.ProjectError):
            await authority.before_dispatch(stale_wire, lease, "revoked")
        jobs.finish(self.view.path, record)
        with cloud_research._transaction() as db:
            rows = db.execute(
                "SELECT state,funding,charged_units,observed_input,observed_output "
                "FROM provider_attempts_v1"
            ).fetchall()
            self.assertEqual([tuple(row) for row in rows], [("settled", "personal", None, 100, 10)])


if __name__ == "__main__":
    unittest.main()
