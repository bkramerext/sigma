"""Local composition prerequisites, exercised without provider I/O."""

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI

from sigma import api, cloud_auth
from sigma.provider_registration import ProviderRegistration


class LocalProviderCompositionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        environment = patch.dict(
            os.environ,
            {
                "SIGMA_CLOUD_AUTH_ENABLED": "1",
                "SIGMA_CLOUD_AUTH_LOCAL": "1",
                "SIGMA_CLOUD_AUTH_HOME": str(self.root / "auth"),
                "SIGMA_CLOUD_PUBLIC_ORIGIN": "http://127.0.0.1:5173",
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "admin@example.invalid",
                "SIGMA_MOCK_AUTH": "0",
            },
            clear=True,
        )
        environment.start()
        self.addCleanup(environment.stop)

    def test_default_composition_preserves_unconfigured_local_application(self):
        application = FastAPI()
        api._compose_provider_registration(application)
        self.assertFalse(getattr(application.state, "provider_registration_enabled", False))
        self.assertIsNone(getattr(application.state, "provider_registration", None))
        self.assertFalse(
            any(getattr(route, "path", None) == "/api/ai/providers" for route in application.routes)
        )
        self.assertFalse((self.root / "auth" / "provider-registration").exists())

    def test_explicit_invalid_activation_does_not_mount(self):
        application = FastAPI()
        with patch.dict(os.environ, {"SIGMA_PROVIDER_REGISTRATION_ENABLED": "invalid"}):
            with self.assertRaises(RuntimeError):
                api._compose_provider_registration(application)
        self.assertFalse(getattr(application.state, "provider_registration_enabled", False))
        self.assertFalse(
            any(getattr(route, "path", None) == "/api/ai/providers" for route in application.routes)
        )

    def test_real_private_store_initializes_and_reopens(self):
        cfg = cloud_auth.config()
        self.assertIsNone(cfg.error)
        self.assertIsNotNone(cfg.database)
        first = api._prepare_provider_registration()
        self.assertIsInstance(first, ProviderRegistration)
        directory = self.root / "auth" / "provider-registration"
        database = directory / "provider-settings.sqlite3"
        for path in (directory, database):
            self.assertEqual(path.stat().st_uid, os.getuid())
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0)
        saved = first.store.initialize("composition-fixture-owner")
        second = api._prepare_provider_registration()
        self.assertEqual(second.store.initialize("composition-fixture-owner"), saved)

    def test_prepare_refuses_symlinked_settings_store(self):
        api._prepare_provider_registration()
        database = self.root / "auth" / "provider-registration" / "provider-settings.sqlite3"
        outside = self.root / "outside.sqlite3"
        outside.write_bytes(b"sentinel")
        database.unlink()
        database.symlink_to(outside)
        with self.assertRaises((OSError, RuntimeError)):
            api._prepare_provider_registration()
        self.assertEqual(outside.read_bytes(), b"sentinel")

    def test_prepare_requires_verified_account_scoping(self):
        with patch.dict(os.environ, {"SIGMA_CLOUD_AUTH_ENABLED": "0"}):
            with self.assertRaises(RuntimeError):
                api._prepare_provider_registration()


if __name__ == "__main__":
    unittest.main()
