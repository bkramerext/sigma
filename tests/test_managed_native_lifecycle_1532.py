"""Offline controls for scoped native research and paper task lifetimes."""

import asyncio
import unittest
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, patch

from sigma import papers, research_sessions as rs
from sigma.projects import ProjectError
from sigma.provider_managed_legacy import (
    NativeLegacySelection,
    current_native_selection,
    use_native_selection,
)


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
            self.assertIs(
                rs._native_session_authority("/project", "project"), self.authority
            )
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
