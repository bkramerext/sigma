"""C1 composition is inactive until a separately approved release.

No provider requests, deployment, or funded jobs in these tests.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI, HTTPException, Request

from sigma import api, cloud_auth, cloud_workspaces, proposals
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_registration import ProviderRegistration


class ProviderCompositionTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_inactive_preserves_legacy_and_does_not_prepare_storage(self):
        application = FastAPI()

        @application.get("/legacy")
        async def legacy():
            return {"legacy": True}

        before = tuple(application.routes)
        self.assertNotIn(
            "/api/ai/providers", [getattr(route, "path", None) for route in api.app.routes]
        )
        with (
            patch.dict(os.environ, {"SIGMA_PROVIDER_REGISTRATION_ENABLED": "0"}),
            patch.object(api, "_prepare_provider_registration") as prepare,
        ):
            api._compose_provider_registration(application)
            self.assertEqual(tuple(application.routes), before)
            prepare.assert_not_called()
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as client:
                self.assertEqual((await client.get("/legacy")).json(), {"legacy": True})
                self.assertEqual((await client.get("/api/ai/providers")).status_code, 404)
        request = Request({"type": "http", "app": application})
        self.assertIsNone(api._provider_execution_context(request))

    def test_environment_cannot_bypass_source_release_gate(self):
        application = FastAPI()
        before = tuple(application.routes)
        for requested in ("1", "true", "unexpected"):
            with (
                patch.dict(os.environ, {"SIGMA_PROVIDER_REGISTRATION_ENABLED": requested}),
                patch.object(api, "_prepare_provider_registration") as prepare,
                self.assertRaisesRegex(RuntimeError, "release has not been approved"),
            ):
                api._compose_provider_registration(application)
            prepare.assert_not_called()
            self.assertEqual(tuple(application.routes), before)
            self.assertIsNone(getattr(application.state, "provider_registration", None))

    def test_registration_storage_denies_symlink_and_insecure_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cfg = cloud_auth.Config(True, None, None, None, None, root / "access.sqlite3", None)
            directory = root / "provider-registration"
            directory.mkdir(mode=0o700)
            database = directory / "provider-settings.sqlite3"
            target = root / "untouched"
            target.write_text("not a database")
            database.symlink_to(target)
            with (
                patch.object(cloud_auth, "config", return_value=cfg),
                patch.object(cloud_workspaces, "account_scoping_enabled", return_value=True),
            ):
                with self.assertRaises(OSError):
                    api._prepare_provider_registration()
                self.assertEqual(target.read_text(), "not a database")
                database.unlink()
                database.touch(mode=0o644)
                database.chmod(0o644)
                with self.assertRaisesRegex(RuntimeError, "database is not private"):
                    api._prepare_provider_registration()
                database.unlink()
                registration = api._prepare_provider_registration()
            self.assertIsInstance(registration, ProviderRegistration)
            self.assertEqual(database.stat().st_mode & 0o777, 0o600)

    async def test_isolated_composition_mount_requires_verified_execution_context(self):
        # Test-only source gate override on a fresh app, never the deployed app.
        with tempfile.TemporaryDirectory() as temporary:
            application = FastAPI()
            registration = ProviderRegistration(Path(temporary))
            cfg = cloud_auth.Config(False, None, None, None, None, None, None)
            with (
                patch.dict(os.environ, {"SIGMA_PROVIDER_REGISTRATION_ENABLED": "1"}),
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(api, "_prepare_provider_registration", return_value=registration),
                patch.object(cloud_auth, "config", return_value=cfg),
                patch.object(cloud_auth, "current_principal", return_value=None),
                patch.object(cloud_workspaces, "current", return_value=None),
                patch.object(cloud_auth, "verified_provider_session_generation", return_value=None),
                patch.object(cloud_auth, "resolve_session", return_value=None),
                patch.object(registration.store, "initialize") as initialize,
            ):
                api._compose_provider_registration(application)
                self.assertIs(application.state.provider_registration, registration)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=application), base_url="http://test"
                ) as client:
                    response = await client.get("/api/ai/providers")
                    self.assertEqual(response.status_code, 401)
                initialize.assert_not_called()
            request = Request({"type": "http", "app": application})
            with self.assertRaises(HTTPException) as denied:
                api._provider_execution_context(request)
            self.assertEqual(denied.exception.status_code, 503)

            principal = cloud_auth.Principal("owner", "member@example.invalid", "member")
            browser = BrowserAuthority("owner", "generation", "synthetic-proof")
            workspace = cloud_workspaces.Workspace(
                "workspace", "hash", Path(temporary), verified_subject="other-owner"
            )
            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                patch.object(cloud_auth, "config", return_value=cfg),
                patch.object(cloud_auth, "_raw_session", return_value="synthetic-proof"),
                patch.object(cloud_auth, "current_principal", return_value=principal),
                patch.object(BrowserAuthority, "verify", return_value=browser),
                patch.object(cloud_workspaces, "current", return_value=workspace),
                self.assertRaises(HTTPException) as mismatch,
            ):
                api._provider_execution_context(request)
            self.assertEqual(mismatch.exception.status_code, 401)

            del application.state.provider_registration
            with (
                patch.object(api, "_PROVIDER_RELEASE_READY", True),
                self.assertRaises(HTTPException) as missing,
            ):
                api._provider_execution_context(request)
            self.assertEqual(missing.exception.status_code, 503)


    async def test_registered_proposal_control_does_not_require_provider_selection(self):
        application = FastAPI()
        application.router.routes.extend(api.app.router.routes)
        payload = {
            "path": "project.sigma",
            "expected_project_id": "project",
            "expected_binding": "previous-connection",
            "request_id": "00000000-0000-0000-0000-000000000001",
        }
        with (
            patch.object(api, "_provider_execution_context", return_value=(object(), object())),
            patch.object(api, "require_cloud_inference_binding") as legacy,
            patch.object(
                proposals, "cancel_inference", return_value={"status": "cancelled"}
            ) as cancel,
            patch.object(
                proposals, "inference_status", return_value={"status": "uncertain"}
            ) as status,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as client:
                response = await client.post("/api/projects/proposals/cancel", json=payload)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"status": "cancelled"})
                response = await client.get(
                    "/api/projects/strategy-inference/status", params=payload
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"status": "uncertain"})
            args = (payload["path"], payload["expected_project_id"], payload["request_id"])
            cancel.assert_awaited_once_with(*args)
            status.assert_called_once_with(*args)
            legacy.assert_not_called()

    async def test_proposal_control_rejects_invalid_registration_and_preserves_legacy(self):
        application = FastAPI()
        application.router.routes.extend(api.app.router.routes)
        payload = {
            "path": "project.sigma",
            "expected_project_id": "project",
            "expected_binding": "connection",
            "request_id": "00000000-0000-0000-0000-000000000001",
        }
        with (
            patch.object(api, "require_cloud_inference_binding") as legacy,
            patch.object(
                proposals, "cancel_inference", return_value={"status": "cancelled"}
            ) as cancel,
            patch.object(
                proposals, "inference_status", return_value={"status": "completed"}
            ) as status,
        ):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application), base_url="http://test"
            ) as client:
                with patch.object(
                    api, "_provider_execution_context", side_effect=HTTPException(401, "Denied")
                ):
                    response = await client.post("/api/projects/proposals/cancel", json=payload)
                    self.assertEqual(response.status_code, 401)
                    response = await client.get(
                        "/api/projects/strategy-inference/status", params=payload
                    )
                    self.assertEqual(response.status_code, 401)
                cancel.assert_not_called()
                status.assert_not_called()
                legacy.assert_not_called()
                with patch.object(api, "_provider_execution_context", return_value=None):
                    response = await client.post("/api/projects/proposals/cancel", json=payload)
                    self.assertEqual(response.status_code, 200)
                    response = await client.get(
                        "/api/projects/strategy-inference/status", params=payload
                    )
                    self.assertEqual(response.status_code, 200)
            self.assertEqual(legacy.await_count, 2)
            legacy.assert_awaited_with("connection", "project", "project.sigma")


if __name__ == "__main__":
    unittest.main()
