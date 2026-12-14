"""Offline registered Personal native claim with independently signed fixture evidence."""

import hashlib
import hmac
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
    openai_connection,
    projects,
    research_role_ingress,
)
from sigma.inference_adapter import Limits, dispatch_openai, prepare_openai
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_openai_authority import context_scope
from sigma.provider_personal_evidence import (
    PersonalBoundObservation,
    SignedPersonalObservation,
    VerifiedPersonalBoundSource,
)
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_resolver import AttemptRequest
from sigma.provider_router import VerifiedSession, _authorized
from sigma.provider_workspace_operations import (
    WorkspaceJob,
    WorkspaceOperation,
    complete_workspace,
    finish_workspace,
    replay_workspace,
    semantic_digest,
    start_workspace,
    workspace_scope_key,
)


class RegisteredPersonalAcceptance(unittest.IsolatedAsyncioTestCase):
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
        now = [1000]
        key = b"fixture-only-independent-issuer-key" * 2
        observation = PersonalBoundObservation(
            self.owner,
            self.view.project.id,
            scope.connection_id,
            scope.inference_principal,
            scope.authorization_generation,
            "gpt-6.1-sol",
            "high",
            50,
            990,
            1100,
            "offline-fixture",
            "bounded_direct_subscription_generation",
        )
        signature = hmac.new(key, observation.canonical(), hashlib.sha256).hexdigest()
        source = VerifiedPersonalBoundSource(
            verifier_key=key,
            observations=(SignedPersonalObservation(observation, signature),),
            clock=lambda: now[0],
        )
        registry_path = self.registration.store._path.parent
        self.registration = ProviderRegistration(registry_path, personal_source=source)
        resolver = self.registration._resolver(self.browser)
        session = VerifiedSession(self.owner, self.browser.generation)
        cache_key = hashlib.sha256(b"chatgptfixture-personal-token").hexdigest()
        cached = openai_connection._CredentialState(
            result={"status": "connected", "checked_at": "fixture", "ttl_seconds": 300},
            checked_at=time.monotonic(),
            known={"gpt-6.1-sol"},
            last_verified_at=time.monotonic(),
        )
        fixture_cache = patch.dict(openai_connection._credential_states, {cache_key: cached})
        fixture_cache.start()
        self.addCleanup(fixture_cache.stop)
        store = self.registration.store
        snapshot_fence = self.registration.snapshot_fence(self.browser)
        async with snapshot_fence(session, scope.connection_id) as snapshot:
            authorized = _authorized(snapshot)
            self.assertEqual(authorized.get(scope.connection_id), "chatgpt")
            cap, evidence = next(
                pair for pair in snapshot.models if pair[0].model_id == observation.model
            )
            self.assertEqual(cap.efforts, (("high", "High"),))
            result = store.mutate(
                self.owner,
                self.browser.generation,
                str(uuid4()),
                action="preference",
                expected_revision="0",
                connection_id=scope.connection_id,
                model_id=observation.model,
                thinking_id=observation.effort,
                verified_connections=authorized,
                current_scope=scope,
                capability=cap,
                evidence=evidence,
            )
            self.assertEqual(result["status"], "applied")
        sponsor = opaque_connection_id(
            self.owner, "chatgpt_sponsored", "cloud_service_api_key:owner-hash"
        )
        async with snapshot_fence(session, sponsor) as snapshot:
            assert snapshot.scope is not None
            cap, evidence = next(
                pair for pair in snapshot.models if pair[0].model_id == observation.model
            )
            result = store.mutate(
                self.owner,
                self.browser.generation,
                str(uuid4()),
                action="preference",
                expected_revision="0",
                connection_id=sponsor,
                model_id=observation.model,
                thinking_id=observation.effort,
                verified_connections=_authorized(snapshot),
                current_scope=snapshot.scope,
                capability=cap,
                evidence=evidence,
            )
            self.assertEqual(result["status"], "applied")
        selected = await resolver.selection(self.view.project.id, self.view.path)
        self.assertEqual(selected.kind, "chatgpt")
        self.assertEqual(self.registration.funding_for(selected), "personal")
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
        # A lower-priority sponsored lease obtained before evidence validity
        # cannot claim after the real locked Personal grant regains eligibility.
        now[0] = 980
        stale_sponsor = await resolver.route(request)
        self.assertEqual(stale_sponsor.binding.connection_id, sponsor)
        sponsor_lease = await stale_sponsor.authority.resolve(stale_sponsor.binding)
        sponsor_payload = {
            "model": observation.model,
            "store": False,
            "reasoning": {"effort": observation.effort},
            "max_output_tokens": 50,
            "input": [{"role": "user", "content": "Fixture"}],
        }
        sponsor_wire = prepare_openai(
            stale_sponsor.binding, sponsor_payload, budget.limits
        ).admission
        now[0] = 1000
        with self.assertRaisesRegex(projects.ProjectError, "Saved provider selection changed"):
            await stale_sponsor.authority.before_dispatch(
                sponsor_wire, sponsor_lease, "stale-sponsor"
            )
        with cloud_research._transaction() as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM provider_attempts_v1").fetchone()[0], 0
            )
        route = await resolver.route(request)
        authority = route.authority
        self.assertEqual(route.binding.connection_id, scope.connection_id)
        payload = {
            "model": selected.model,
            "store": False,
            "stream": True,
            "reasoning": {"effort": selected.effort},
            "max_output_tokens": 50,
            "input": [{"role": "user", "content": "Fixture"}],
        }
        binding = route.binding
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
        stale_route = await resolver.route(request)
        stale = stale_route.binding
        authority = stale_route.authority
        lease = await authority.resolve(stale)
        stale_wire = prepare_openai(stale, payload, budget.limits).admission
        now[0] = 1100
        with self.assertRaisesRegex(
            projects.ProjectError, "Saved provider selection changed|output-bound evidence"
        ):
            await authority.before_dispatch(stale_wire, lease, "expired-proof")
        now[0] = 1000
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
        # Project-only evidence cannot admit standalone chat. An independently
        # signed observation for the tagged workspace is required, and neither
        # a successful project call nor the saved preference is sufficient.
        with self.assertRaisesRegex(projects.ProjectError, "Personal scope output-bound"):
            await resolver.workspace_selection()
        workspace_observation = replace(
            observation,
            project=workspace_scope_key(workspace.workspace_id),
            evidence_id="offline-workspace-fixture",
        )
        workspace_signature = hmac.new(
            key, workspace_observation.canonical(), hashlib.sha256
        ).hexdigest()
        workspace_source = VerifiedPersonalBoundSource(
            verifier_key=key,
            observations=(
                SignedPersonalObservation(observation, signature),
                SignedPersonalObservation(workspace_observation, workspace_signature),
            ),
            clock=lambda: now[0],
        )
        registration = ProviderRegistration(registry_path, personal_source=workspace_source)
        workspace_selected = await registration.workspace_selection(self.browser)
        self.assertEqual(workspace_selected.kind, "chatgpt")
        operation = WorkspaceOperation(
            workspace.workspace_id,
            "chat_turn",
            str(uuid4()),
            str(uuid4()),
            semantic_digest({"text": "Fixture", "model": workspace_selected.model}),
            semantic_digest({"text": "Fixture"}),
        )
        workspace_budget = replace(budget, call_limit=1)
        with self.assertRaisesRegex(projects.ProjectError, "Subscription dollar liability"):
            start_workspace(
                self.browser,
                operation,
                workspace_selected,
                replace(workspace_budget, cost_scope="all_provider"),
            )
        job = start_workspace(self.browser, operation, workspace_selected, workspace_budget)
        assert isinstance(job, WorkspaceJob)
        with self.assertRaisesRegex(projects.ProjectError, "may already have reached"):
            replay_workspace(self.browser, operation)
        workspace_route = await registration.workspace_route(self.browser, job, workspace_budget)
        workspace_wire = prepare_openai(workspace_route.binding, payload, workspace_budget.limits)
        observations = []

        async def workspace_handler(native: httpx.Request):
            self.assertEqual(native.headers["Authorization"], "Bearer fixture-personal-token")
            self.assertEqual(native.content, workspace_wire.admission.body)
            response = {
                "id": "resp_workspace_fixture",
                "status": "completed",
                "model": workspace_selected.model,
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": "accepted"}]}
                ],
                "usage": {"input_tokens": 100, "output_tokens": 10},
            }
            events = [
                {
                    "type": "response.created",
                    "sequence_number": 0,
                    "response": {"id": "resp_workspace_fixture"},
                },
                {"type": "response.completed", "sequence_number": 1, "response": response},
            ]
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream"},
                content="".join("data: " + json.dumps(event) + "\n\n" for event in events).encode(),
            )

        try:
            await dispatch_openai(
                workspace_wire,
                limits=workspace_budget.limits,
                authority=workspace_route.authority,
                transport=httpx.MockTransport(workspace_handler),
                on_observation=observations.append,
            )
            self.assertEqual(len(observations), 1)
            published = complete_workspace(
                self.browser, job, lambda: {"text": "accepted"}, observations[0]
            )
            self.assertEqual(published, {"text": "accepted"})
        finally:
            finish_workspace(job)
        self.assertEqual(replay_workspace(self.browser, operation), published)
        self.assertEqual(
            replay_workspace(
                self.browser,
                replace(
                    operation, input_sha256=semantic_digest({"text": "Fixture", "model": "new"})
                ),
            ),
            published,
        )
        with self.assertRaisesRegex(projects.ProjectError, "different request"):
            replay_workspace(self.browser, replace(operation, semantic_v2_sha256="0" * 64))
        with self.assertRaisesRegex(projects.ProjectError, "identity unavailable"):
            replay_workspace(replace(self.browser, owner="another-owner"), operation)
        self.assertEqual(
            start_workspace(
                self.browser,
                operation,
                replace(workspace_selected, selection_revision="rotated-fixture-revision"),
                workspace_budget,
            ),
            published,
        )
        with cloud_research._transaction() as db:
            row = db.execute(
                "SELECT state,funding,tariff,charged_units,held_units,observed_input,observed_output "
                "FROM provider_attempts_v1 WHERE attempt_id=?",
                (job.attempt_id,),
            ).fetchone()
            self.assertEqual(tuple(row), ("settled", "personal", None, None, None, 100, 10))

        async with ai_store.transaction_at(directory) as state:
            state["accounts"]["fixture-account"].pop("access_token")
        self.assertEqual(replay_workspace(self.browser, operation), published)
        with self.assertRaises(projects.ProjectError):
            await authority.before_dispatch(stale_wire, lease, "revoked")
        jobs.finish(self.view.path, record)
        with cloud_research._transaction() as db:
            rows = db.execute(
                "SELECT state,funding,charged_units,observed_input,observed_output "
                "FROM provider_attempts_v1 ORDER BY attempt_id"
            ).fetchall()
            self.assertEqual(
                [tuple(row) for row in rows], [("settled", "personal", None, 100, 10)] * 2
            )


if __name__ == "__main__":
    unittest.main()
