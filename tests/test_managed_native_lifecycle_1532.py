"""Offline controls for scoped native research and paper task lifetimes."""

import asyncio
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch

from sigma import papers
from sigma import research_sessions as rs
from sigma.projects import ProjectError
from sigma.provider_managed_legacy import (
    NativeLegacySelection,
    current_native_selection,
    use_native_selection,
)
from sigma.research_budget import BudgetExceeded
from sigma.research_curation_port import CurationPort


class NativeTaskScopeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.selected = SimpleNamespace(model="gpt-test", effort="medium")
        self.authority = NativeLegacySelection(
            cast(Any, object()),
            cast(Any, object()),
            cast(Any, self.selected),
            "project",
            "/project",
        )
        self.credential = {
            "identity": "original-native-account",
            "mode": "chatgpt",
            "status": "connected",
            "token": "fixture-token",
        }

    async def test_background_task_inherits_scope_after_request_context_exits(self):
        release = asyncio.Event()

        async def worker():
            await release.wait()
            return rs._native_session_authority("/project", "project", required=True)

        with use_native_selection(self.authority):
            task = asyncio.create_task(worker())
        self.assertIsNone(current_native_selection())
        release.set()
        self.assertIs(await task, self.authority)
        with self.assertRaisesRegex(ProjectError, "explicit managed native"):
            rs._native_session_authority("/project", "project", required=True)

    def test_scope_cannot_cross_project_or_path(self):
        self.assertIsNone(rs._native_session_authority(None, None))
        with use_native_selection(self.authority):
            self.assertIs(rs._native_session_authority("/project", "project"), self.authority)
            for path, project in (("/other", "project"), ("/project", "other")):
                with (
                    self.subTest(path=path, project=project),
                    self.assertRaisesRegex(ProjectError, "project identity changed"),
                ):
                    rs._native_session_authority(path, project)

    async def test_native_paper_scope_is_authoritative_even_without_model_selector(self):
        with (
            use_native_selection(self.authority),
            patch.object(
                NativeLegacySelection,
                "refresh_for_attempt",
                new_callable=AsyncMock,
                return_value=self.authority,
            ) as refresh,
            patch.object(
                NativeLegacySelection,
                "verify_context",
                new_callable=AsyncMock,
                return_value=self.credential,
            ) as verify,
            patch(
                "sigma.global_research_settings.load_config",
                side_effect=AssertionError("ambient preferences consulted"),
            ),
        ):
            self.assertEqual(
                papers._paper_call_selection_settings(),
                {"ai_model": "gpt-test", "reasoning_effort": "medium"},
            )
            authority, credential, config = await papers._native_paper_call_config(
                self.authority,
                self.credential,
                {"model": "ambient-model", "reasoning_effort": "high"},
                "project",
                "/project",
            )
            self.assertIs(authority, self.authority)
            refresh.assert_awaited_once_with(slot="primary", task=None)
            with self.assertRaisesRegex(ProjectError, "explicit attempt authority"):
                await papers._paper_connection_at_dispatch(self.credential, {}, "/project")
            self.assertEqual(credential, self.credential)
            self.assertEqual(config["model"], "gpt-test")
            self.assertEqual(config["reasoning_effort"], "medium")
            verify.assert_awaited_once_with(self.credential)

    async def test_native_paper_wrong_project_rejects_before_credential_lookup(self):
        with (
            use_native_selection(self.authority),
            patch.object(
                NativeLegacySelection, "refresh_for_attempt", new_callable=AsyncMock
            ) as refresh,
            patch.object(NativeLegacySelection, "verify_context", new_callable=AsyncMock) as verify,
            self.assertRaisesRegex(ProjectError, "project identity changed"),
        ):
            await papers._native_paper_call_config(
                self.authority, self.credential, {}, "project", "/other"
            )
        refresh.assert_not_awaited()
        verify.assert_not_awaited()

    async def test_native_paper_credential_change_never_falls_back(self):
        with (
            use_native_selection(self.authority),
            patch.object(
                NativeLegacySelection,
                "refresh_for_attempt",
                new_callable=AsyncMock,
                return_value=self.authority,
            ),
            patch.object(
                NativeLegacySelection,
                "verify_context",
                new_callable=AsyncMock,
                side_effect=ProjectError("Managed native credential changed."),
            ),
            patch(
                "sigma.openai_connection.auth_context",
                side_effect=AssertionError("ambient auth consulted"),
            ),
            self.assertRaisesRegex(ProjectError, "credential changed"),
        ):
            await papers._native_paper_call_config(
                self.authority, self.credential, {}, "project", "/project"
            )

    def test_orphan_history_read_does_not_consult_ambient_ledger(self):
        record = {
            "id": "orphan",
            "status": "queued",
            "project_id": "project",
            "project_path": "/project",
            "managed_native_execution": True,
        }
        with (
            patch.object(
                rs.cloud_research,
                "billing_enabled",
                side_effect=AssertionError("ambient billing consulted"),
            ),
            patch.object(rs, "_save") as save,
        ):
            self.assertIs(rs._recover(record), record)
        save.assert_not_called()

    async def test_reconnect_never_relaunches_marked_orphan(self):
        record = {
            "id": "orphan",
            "status": "queued",
            "project_id": "project",
            "project_path": "/project",
            "managed_native_execution": True,
        }
        with (
            patch.object(rs.cloud_research, "billing_enabled", return_value=True),
            patch.object(rs, "_all", return_value=[record]),
            patch.object(rs.cloud_research, "reconcile_orphaned_jobs") as reconcile,
            patch.object(rs, "_worker", new_callable=AsyncMock) as worker,
        ):
            await rs.ensure_queued_workers("/project")
        reconcile.assert_not_called()
        worker.assert_not_awaited()

    async def test_resume_without_scope_denied_before_accounting_or_worker(self):
        record = {
            "id": "orphan",
            "status": "paused",
            "project_id": "project",
            "project_path": "/project",
            "managed_native_execution": True,
        }
        with (
            patch("sigma.memory_guard.require_capacity"),
            patch.object(rs, "_read", return_value=record),
            patch.object(rs.cloud_research, "billing_enabled") as billing,
            patch.object(rs, "_worker", new_callable=AsyncMock) as worker,
            self.assertRaisesRegex(ProjectError, "explicit managed native"),
        ):
            await rs.control_session("/project", "orphan", "resume")
        billing.assert_not_called()
        worker.assert_not_awaited()

    async def test_role_send_rejects_changed_model_before_wire_or_transport(self):
        record = {
            "id": "run",
            "mode": "chatgpt",
            "project_path": "/project",
            "project_id": "project",
            "identity_hash": rs._digest(self.credential["identity"]),
            "model": "wrong-model",
            "reasoning_effort": "medium",
            "managed_native_execution": True,
        }
        with (
            use_native_selection(self.authority),
            patch.object(rs, "_require_current_local_backend"),
            patch.object(rs.rq_bounded_admission, "validate_execution_record", return_value=None),
            patch.object(rs, "auth_context", new_callable=AsyncMock, return_value=self.credential),
            patch.object(rs, "_role_schema_model") as wire,
            self.assertRaisesRegex(ProjectError, "dispatch identity changed"),
        ):
            await rs._call_provider(record, "investigator", {})
        wire.assert_not_called()

    async def test_paper_native_scope_cannot_mix_registered_route(self):
        with (
            use_native_selection(self.authority),
            patch.object(
                papers.paper_inference, "route_for", new_callable=AsyncMock, return_value=object()
            ),
            patch.object(papers.paper_inference, "dispatch", new_callable=AsyncMock) as dispatch,
            self.assertRaisesRegex(ProjectError, "cannot mix registered"),
        ):
            await papers._provider({}, self.credential, {}, "project", "/project")
        dispatch.assert_not_awaited()

    async def test_role_existing_reservation_denial_prevents_physical_send(self):
        record = {
            "id": "run",
            "mode": "chatgpt",
            "project_path": "/project",
            "project_id": "project",
            "identity_hash": rs._digest(self.credential["identity"]),
            "model": "gpt-test",
            "reasoning_effort": "medium",
            "managed_native_execution": True,
        }
        payload = {
            "model": "gpt-test",
            "reasoning": {"effort": "medium"},
            "stream": True,
        }
        with (
            use_native_selection(self.authority),
            patch.object(rs, "_require_current_local_backend"),
            patch.object(rs.rq_bounded_admission, "validate_execution_record", return_value=None),
            patch.object(rs, "auth_context", new_callable=AsyncMock, return_value=self.credential),
            patch.object(rs, "_role_schema_model"),
            patch.object(rs, "_role_request_payload", return_value=payload),
            patch.object(rs, "_assert_safe_role_request"),
            patch.object(rs, "_assert_saved_role_input_matches"),
            patch.object(rs, "_session_log_context", return_value=None),
            patch.object(rs, "_call_timeout_seconds", return_value=20.0),
            patch.object(rs, "_sponsor_inference_diagnostic"),
            patch.object(rs.login_activity, "require_execution_access"),
            patch.object(NativeLegacySelection, "verify_context", new_callable=AsyncMock),
            patch.object(
                NativeLegacySelection,
                "require_session_reservation",
                new_callable=AsyncMock,
                side_effect=ProjectError("original reservation unavailable"),
            ) as require,
            patch(
                "sigma.model_dispatch.private_response_if_selected", new_callable=AsyncMock
            ) as ambient_worker,
            patch.object(rs.httpx, "AsyncClient") as transport,
            self.assertRaisesRegex(ProjectError, "original reservation unavailable"),
        ):
            await rs._call_provider(record, "investigator", {}, step_id="reserved-role")
        require.assert_awaited_once_with(self.credential, "run", "reserved-role")
        ambient_worker.assert_not_awaited()
        transport.assert_not_called()

    async def test_compiler_existing_reservation_checked_before_transport_context(self):
        with (
            patch.object(
                NativeLegacySelection,
                "require_session_reservation",
                new_callable=AsyncMock,
                side_effect=ProjectError("original reservation unavailable"),
            ) as require,
            self.assertRaisesRegex(ProjectError, "original reservation unavailable"),
        ):
            async with rs._native_compiler_dispatch_check(
                self.authority, self.credential, "run", "compiler"
            ):
                self.fail("transport entered")
        require.assert_awaited_once_with(self.credential, "run", "compiler")

    async def test_curation_port_requires_session_owned_authority_for_managed_record(self):
        record = {"id": "run", "project_id": "project", "managed_native_execution": True}
        payload = {"model": "gpt-test", "reasoning": {"effort": "medium"}}
        port = SimpleNamespace(authorize_dispatch=None)
        with self.assertRaisesRegex(BudgetExceeded, "curation authority unavailable"):
            await CurationPort.check_dispatch(
                cast(Any, port), record, "/project", self.credential, payload, "curation"
            )
        port.authorize_dispatch = rs._authorize_curation_dispatch
        with self.assertRaisesRegex(ProjectError, "explicit managed native"):
            await CurationPort.check_dispatch(
                cast(Any, port), record, "/project", self.credential, payload, "curation"
            )
        with (
            use_native_selection(self.authority),
            patch.object(
                NativeLegacySelection, "require_session_reservation", new_callable=AsyncMock
            ) as require,
        ):
            await CurationPort.check_dispatch(
                cast(Any, port), record, "/project", self.credential, payload, "curation"
            )
            require.assert_awaited_once_with(self.credential, "run", "curation")
            with self.assertRaisesRegex(ProjectError, "curation selection changed"):
                await CurationPort.check_dispatch(
                    cast(Any, port),
                    record,
                    "/project",
                    self.credential,
                    {**payload, "model": "other"},
                    "curation",
                )
            require.assert_awaited_once()

    async def test_curation_port_preserves_unmanaged_legacy_dispatch(self):
        port = SimpleNamespace(authorize_dispatch=None)
        await CurationPort.check_dispatch(
            cast(Any, port), {}, "/project", self.credential, {}, "curation"
        )

    async def test_existing_role_wire_uses_real_original_session_reservation(self):
        import json
        import sqlite3
        import tempfile
        from contextlib import ExitStack, asynccontextmanager, nullcontext
        from dataclasses import replace
        from pathlib import Path
        from unittest.mock import Mock
        from uuid import uuid4

        import httpx

        from sigma import (
            chat,
            cloud_auth,
            cloud_research,
            cloud_workspaces,
            provider_lifecycle,
            provider_native_claims,
            provider_openai_authority,
            provider_project_fence,
        )
        from sigma.provider_admission import FencedQuota
        from sigma.provider_lifecycle import BrowserAuthority, FencedRole
        from sigma.provider_project_fence import ExecutionIdentity, ProjectAdmission
        from sigma.provider_router import SelectedProvider
        from sigma.provider_routing import CatalogScope

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        project_path = root / "fixture.sigma"
        project_path.mkdir()
        database = root / "ledger.sqlite"
        auth = sqlite3.connect(":memory:")
        self.addCleanup(auth.close)
        auth.execute("BEGIN IMMEDIATE")
        principal = cloud_auth.Principal("owner", "owner@example.invalid", "member")
        live = FencedRole(principal, auth)
        workspace = cloud_workspaces.Workspace(
            "workspace", "hash", root, principal.email, principal.subject
        )
        quota = FencedQuota(workspace, False, False, 200_000_000, 200_000_000, 500_000, None, True)
        browser = BrowserAuthority("owner", "generation", "proof")
        scope = CatalogScope("owner", "connection", "openai", "principal", None, None, "g", "v")
        selected = SelectedProvider(
            "connection",
            "chatgpt_sponsored",
            "openai",
            "gpt-6-luna",
            "low",
            scope,
            "1",
            "1",
            "chatgpt",
        )
        registration = Mock()
        registration.store.dispatch_fence.return_value = nullcontext()
        session_id, key, call_id = str(uuid4()), str(uuid4()), uuid4().hex
        authority = NativeLegacySelection(
            registration,
            browser,
            selected,
            "project",
            str(project_path),
            execution=ExecutionIdentity("session", key),
            session_reservation_port=provider_native_claims.require_native_session_reservation,
        )
        proof = ProjectAdmission(
            browser.owner,
            workspace.workspace_id,
            authority.project_id,
            authority.path,
            project_path.name,
            ExecutionIdentity("session", session_id),
            (0, None),
        )
        record = {
            "id": session_id,
            "project_id": authority.project_id,
            "project_path": authority.path,
            "idempotency_key": key,
            "mode": "chatgpt",
            "funding_source": "sponsored_chatgpt",
            "managed_native_execution": True,
            "cost_status": "available",
            "call_limit": 2,
            "maximum_estimated_cost_usd": 0.25,
            "duration_limit_minutes": 1,
            "identity_hash": rs._digest(self.credential["identity"]),
            "model": selected.model,
            "reasoning_effort": selected.effort,
        }
        payload = {
            "model": selected.model,
            "reasoning": {"effort": selected.effort},
            "stream": True,
        }
        output = {"claim": "Fixture result"}
        raw = {
            "status": "completed",
            "usage": {
                "input_tokens": 12,
                "output_tokens": 3,
                "input_tokens_details": {"cached_tokens": 0},
            },
            "output": [
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": json.dumps(output)}],
                }
            ],
        }
        sends = []

        def send(request):
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-token")
            self.assertEqual(json.loads(request.content), payload)
            sends.append(request)
            return httpx.Response(200, content=b"fixture")

        client_class = httpx.AsyncClient

        def client(**kwargs):
            return client_class(transport=httpx.MockTransport(send))

        @asynccontextmanager
        async def writer(*args):
            yield self.credential

        def calls():
            with cloud_research._transaction() as db:
                return [
                    tuple(row)
                    for row in db.execute(
                        "SELECT call_id,status,amount_usd,token_reservation FROM calls"
                    )
                ]

        # Mock only external identity/ACL fencing and provider bytes. The role
        # transport, scoped reservation, SQLite ledger and C's actual gate run.
        with ExitStack() as stack:
            for patcher in (
                patch.object(cloud_research, "_database", return_value=database),
                patch.object(cloud_workspaces, "current", return_value=workspace),
                patch.object(provider_lifecycle, "role_fence", return_value=nullcontext(live)),
                patch.object(provider_lifecycle, "locked_job_quota", return_value=quota),
                patch.object(provider_native_claims, "locked_job_quota", return_value=quota),
                patch.object(
                    provider_native_claims, "current_project_admission", return_value=proof
                ),
                patch.object(
                    provider_project_fence, "execution_locator", return_value=project_path.name
                ),
                patch.object(
                    provider_project_fence, "project_admission_fence", return_value=nullcontext()
                ),
                patch.object(provider_openai_authority, "context_scope", return_value=scope),
                patch.object(provider_openai_authority, "credential_fence", side_effect=writer),
                patch.object(
                    provider_openai_authority, "sponsored_plan_credential_fence", side_effect=writer
                ),
                patch.object(NativeLegacySelection, "resolve", return_value=self.credential),
                patch.object(NativeLegacySelection, "refresh_for_attempt", return_value=authority),
                patch(
                    "sigma.cloud_sponsor.inference_provider",
                    side_effect=AssertionError("ambient provider"),
                ),
                patch.object(
                    cloud_research,
                    "_spend_ceiling_decimal",
                    side_effect=AssertionError("ambient allowance"),
                ),
                patch.object(rs, "_require_current_local_backend"),
                patch.object(
                    rs.rq_bounded_admission, "validate_execution_record", return_value=None
                ),
                patch.object(rs, "_role_schema_model"),
                patch.object(rs, "_role_request_payload", return_value=payload),
                patch.object(rs, "_assert_safe_role_request"),
                patch.object(rs, "_assert_saved_role_input_matches"),
                patch.object(rs, "_session_log_context", return_value=None),
                patch.object(rs, "_call_timeout_seconds", return_value=20.0),
                patch.object(rs, "_sponsor_inference_diagnostic"),
                patch.object(rs.login_activity, "require_execution_access"),
                patch.object(rs, "_validate_role_domain_response", return_value=output),
                patch.object(rs, "completed", return_value=raw),
                patch.object(rs.httpx, "AsyncClient", side_effect=client),
                patch(
                    "sigma.model_dispatch.private_response_if_selected",
                    side_effect=AssertionError("ambient worker"),
                ),
            ):
                stack.enter_context(patcher)
            with use_native_selection(authority):
                cloud_research.prepare_job(record)
                self.assertTrue(cloud_research.claim_job(session_id))
                with self.assertRaises(cloud_research.CloudResearchUnavailable):
                    await rs._call_provider(record, "investigator", {}, step_id=call_id)
                self.assertEqual(sends, [])
                self.assertEqual(calls(), [])
                cloud_research.reserve_call(session_id, call_id, 0.1, 100)
                result, usage = await rs._call_provider(record, "investigator", {}, step_id=call_id)
                self.assertEqual(result, output)
                self.assertIsNotNone(usage)
                assert usage is not None
                self.assertEqual((usage["input_tokens"], usage["output_tokens"]), (12, 3))
                self.assertEqual(calls(), [(call_id, "reserved", 0.1, 100)])
                cloud_research.settle_call(
                    session_id,
                    call_id,
                    input_tokens=usage["input_tokens"],
                    output_tokens=usage["output_tokens"],
                    estimated_cost_usd=0.02,
                )
                self.assertEqual(calls(), [(call_id, "usage_estimated", 0.02, 15)])
                with self.assertRaises(cloud_research.CloudResearchUnavailable):
                    await rs._call_provider(record, "investigator", {}, step_id=call_id)
                self.assertEqual(len(sends), 1)
            personal = replace(authority, selected=replace(selected, kind="chatgpt"))
            with use_native_selection(personal):
                self.assertFalse(cloud_research.billing_enabled())
                with self.assertRaises(cloud_research.CloudResearchUnavailable):
                    await rs._call_provider(record, "investigator", {}, step_id=call_id)
                await rs._call_provider(record, "investigator", {}, step_id=uuid4().hex)
                self.assertEqual(len(sends), 2)
                self.assertEqual(calls(), [(call_id, "usage_estimated", 0.02, 15)])

            # Use the real Session Supervisor orchestration, transport and
            # original Sponsored ledger, not the standalone chat operation.
            record.update(
                status="running",
                session_settings={"supervisor_mode": "none"},
                supervisor_ceiling_calls=1,
                calls_used=1,
                total_token_limit=500_000,
                tokens_used=15,
                tokens_reserved=0,
                estimated_cost_usd=0.02,
                estimated_cost_reserved_usd=0.0,
                problem="Fixture objective",
                steps=[{"status": "completed", "token_usage": usage}],
            )
            assessment = {
                "assessment": "The saved pair warrants continued investigation.",
                "dimensions": {
                    "objective_alignment": 4.0,
                    "originality": 3.0,
                    "substantive_advancement": 3.0,
                    "evidence_validation": 3.0,
                    "research_health": 4.0,
                },
                "action": "continue",
                "recipient": None,
                "guidance": "",
                "breakthrough_candidate": False,
                "breakthrough_detail": "",
            }
            supervisor_raw = {
                "status": "completed",
                "model": selected.model,
                "output_text": json.dumps(assessment),
                "usage": {
                    "input_tokens": 12,
                    "output_tokens": 3,
                    "input_tokens_details": {"cached_tokens": 0},
                },
            }
            pair = [
                {"speaker": "ai_1", "text": "Fixture investigation"},
                {"speaker": "ai_2", "text": "Fixture independent review"},
            ]
            supervisor_sends = []

            def send_supervisor(request):
                wire = json.loads(request.content)
                self.assertEqual(wire["model"], selected.model)
                self.assertEqual(wire["reasoning"], {"effort": selected.effort})
                self.assertNotIn("max_output_tokens", wire)
                self.assertEqual(request.headers["Authorization"], "Bearer fixture-token")
                review = record["supervisor_reviews"][0]
                self.assertEqual(review["attempt_status"], "dispatched_unknown")
                rows = {row[0]: row[1:] for row in calls()}
                self.assertEqual(rows[review["id"]][0], "reserved")
                supervisor_sends.append(request)
                return httpx.Response(200, content=b"fixture")

            @asynccontextmanager
            async def local_gate(*args):
                yield

            with (
                use_native_selection(authority),
                patch.object(rs, "_read", return_value=record),
                patch.object(rs, "_save"),
                patch.object(rs, "_portfolio_global_gate", side_effect=local_gate),
                patch.object(rs, "_supervisor_pair_input", return_value=pair),
                patch.object(
                    chat,
                    "models",
                    return_value={
                        "connection": {"status": "connected"},
                        "models": [{"id": selected.model, "availability": "available"}],
                    },
                ),
                patch.object(chat, "completed", return_value=supervisor_raw),
                patch.object(
                    chat.httpx,
                    "AsyncClient",
                    side_effect=lambda **kwargs: client_class(
                        transport=httpx.MockTransport(send_supervisor)
                    ),
                ),
            ):
                state_lock = asyncio.Lock()
                await rs._portfolio_supervisor_call(
                    session_id, authority.path, "strategy", 1, state_lock
                )
                self.assertEqual(len(supervisor_sends), 1)
                review = record["supervisor_reviews"][0]
                self.assertEqual(review["status"], "completed", review)
                self.assertEqual(review["attempt_status"], "settled")
                self.assertEqual(review["token_usage"], {"input_tokens": 12, "output_tokens": 3})
                rows = {row[0]: row[1:] for row in calls()}
                self.assertEqual(rows[call_id], ("usage_estimated", 0.02, 15))
                self.assertEqual(rows[review["id"]][0], "usage_estimated")
                self.assertEqual(rows[review["id"]][2], 15)
                self.assertEqual(record["tokens_reserved"], 0)
                self.assertEqual(record["calls_used"], 2)
                await rs._portfolio_supervisor_call(
                    session_id, authority.path, "strategy", 1, state_lock
                )
                self.assertEqual(len(supervisor_sends), 1)
                self.assertEqual(len(calls()), 2)

    async def test_native_start_stop_resume_keeps_scope_and_saved_attempts(self):
        import os
        import tempfile
        from dataclasses import replace
        from pathlib import Path
        from uuid import uuid4

        from sigma import cloud_auth, cloud_research, cloud_workspaces, projects
        from sigma.provider_lifecycle import BrowserAuthority
        from sigma.provider_project_fence import ExecutionIdentity
        from sigma.provider_router import SelectedProvider
        from sigma.provider_routing import CatalogScope

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        path = root / "worker.sigma"
        entered = asyncio.Event()
        attempts = []
        session_id = None
        key = str(uuid4())
        selected = SelectedProvider(
            "connection",
            "chatgpt",
            "openai",
            "gpt-6-luna",
            "low",
            CatalogScope("owner", "connection", "openai", "principal", None, None, "g", "v"),
            "1",
            "1",
            "chatgpt",
        )
        configuration = {
            "available": True,
            "model": selected.model,
            "reasoning_effort": selected.effort,
        }

        with (
            patch.dict(
                os.environ,
                {
                    "SIGMA_PROJECTS_ROOT": str(root),
                    "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                },
            ),
            patch.object(cloud_workspaces, "current", return_value=None),
            patch.object(cloud_workspaces, "enabled", return_value=False),
            patch.object(cloud_auth, "local_sponsored_principal", return_value=None),
            patch.object(NativeLegacySelection, "resolve", return_value=self.credential),
            patch.object(rs, "configuration", return_value=configuration),
            patch(
                "sigma.research_reference_content._read_remote",
                side_effect=OSError("Offline fixture: reference unavailable"),
            ),
            patch.object(rs, "_require_current_local_backend"),
            patch.object(rs, "execution_capabilities", return_value=[]),
            patch("sigma.memory_guard.require_capacity"),
        ):
            from research_sessions_part1 import investigation, skeptic, wait_for

            view = projects.initialize_project(
                path, "Native session fixture", "Check a recurrence", research_mode="mathematical"
            )
            strategy = projects.create_strategy(
                path, "Saved approach", "Derive and check boundary conditions."
            ).project.strategies[0]
            limits = rs.save_limits(
                str(path), {**rs.DEFAULT_LIMITS, "research_rounds": 1, "model_calls": 4}
            )
            authority = NativeLegacySelection(
                cast(Any, object()),
                BrowserAuthority("owner", "generation", "proof"),
                selected,
                view.project.id,
                view.path,
                execution=ExecutionIdentity("session", key),
            )

            async def provider(record, role, context, timeout_seconds=None, step_id=None):
                native = current_native_selection()
                self.assertIsNotNone(native)
                assert native is not None
                self.assertIsNotNone(native.execution)
                assert native.execution is not None
                self.assertEqual(native.selected, selected)
                self.assertEqual(record["project_id"], authority.project_id)
                self.assertEqual(record["model"], selected.model)
                self.assertFalse(cloud_research.billing_enabled())
                self.assertIsInstance(step_id, str)
                attempts.append((native.execution.run_id, role, step_id))
                if len(attempts) == 1:
                    entered.set()
                    await asyncio.Event().wait()
                output = investigation(1) if role == "investigator" else skeptic(1, "stop")
                return output, {"input_tokens": 120, "output_tokens": 80}

            async def refresh(native, **_kwargs):
                return native

            with (
                patch.object(rs, "_call", side_effect=provider),
                patch.object(NativeLegacySelection, "refresh_for_attempt", new=refresh),
            ):
                try:
                    with use_native_selection(authority):
                        started = await rs.start_session(
                            view.path,
                            strategy.id,
                            key,
                            view.project.id,
                            self.credential["identity"],
                            expected_limits=limits,
                        )
                    session_id = started["id"]
                    self.assertIsNone(current_native_selection())
                    await asyncio.wait_for(entered.wait(), 5)
                    self.assertEqual(attempts[0][:2], (key, "investigator"))
                    stopped = await rs.control_session(view.path, session_id, "stop")
                    self.assertEqual(stopped["status"], "stopped")
                    old = rs._read(view.path, session_id)
                    self.assertIs(old["managed_native_execution"], True)
                    self.assertEqual(old["steps"][0]["id"], attempts[0][2])
                    with self.assertRaisesRegex(ProjectError, "explicit managed native"):
                        await rs.control_session(view.path, session_id, "resume")
                    self.assertEqual(len(attempts), 1)
                    resumed_authority = replace(
                        authority, execution=ExecutionIdentity("session", session_id)
                    )
                    with use_native_selection(resumed_authority):
                        resumed = await rs.control_session(view.path, session_id, "resume")
                    self.assertEqual(resumed["status"], "queued")
                    self.assertIsNone(current_native_selection())
                    result = await asyncio.wait_for(wait_for(path, session_id), 15)
                    self.assertEqual(result["status"], "ended", result.get("message"))
                    saved = rs._read(view.path, session_id)
                    self.assertEqual(len(saved["artifacts"]), 1)
                    self.assertEqual(saved["steps"][0], old["steps"][0])
                    self.assertEqual(len(attempts), 3)
                    self.assertTrue(all(item[0] == session_id for item in attempts[1:]))
                    self.assertEqual(len({item[2] for item in attempts}), 3)
                finally:
                    if session_id is not None:
                        task = rs._tasks.get(session_id)
                        if task is not None and not task.done():
                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)
