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
            credential, config = await papers._paper_connection_at_dispatch(
                self.credential,
                {"model": "ambient-model", "reasoning_effort": "high"},
                "/project",
            )
            self.assertEqual(credential, self.credential)
            self.assertEqual(config["model"], "gpt-test")
            self.assertEqual(config["reasoning_effort"], "medium")
            verify.assert_awaited_once_with(self.credential)

    async def test_native_paper_wrong_project_rejects_before_credential_lookup(self):
        with (
            use_native_selection(self.authority),
            patch.object(NativeLegacySelection, "verify_context", new_callable=AsyncMock) as verify,
            self.assertRaisesRegex(ProjectError, "project identity changed"),
        ):
            await papers._paper_connection_at_dispatch(self.credential, {}, "/other")
        verify.assert_not_awaited()

    async def test_native_paper_credential_change_never_falls_back(self):
        with (
            use_native_selection(self.authority),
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
            await papers._paper_connection_at_dispatch(self.credential, {}, "/project")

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
