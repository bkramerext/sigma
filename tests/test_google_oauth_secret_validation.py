"""Regression for concatenated Google OAuth client secret input."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sigma.config_secrets import SecretConfigurationError, secret_value
from sigma.local_gemini_config import persist_credentials


class GoogleOAuthSecretValidationTests(unittest.TestCase):
    def test_concatenated_inline_and_file_secrets_are_rejected(self):
        name = "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET"
        secret = "GOCSPX-fixture-secret"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "secret"
            path.write_text(secret * 2)
            for env in ({name: secret * 2}, {name + "_FILE": str(path)}):
                with patch.dict(os.environ, env, clear=True):
                    with self.assertRaises(SecretConfigurationError) as caught:
                        secret_value(name)
                    self.assertNotIn(secret, str(caught.exception))
            path.write_text(secret + "\n")
            with patch.dict(os.environ, {name + "_FILE": str(path)}, clear=True):
                self.assertEqual(secret_value(name), secret)

    def test_persistence_rejects_corrupt_secret_before_creating_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "auth"
            with patch.dict(os.environ, {"SIGMA_CLOUD_AUTH_HOME": str(root)}, clear=True):
                with self.assertRaises(SecretConfigurationError):
                    persist_credentials(
                        {},
                        {"GOOGLE_GEMINI_OAUTH_CLIENT_SECRET": "GOCSPX-testGOCSPX-test"},
                    )
                self.assertFalse(root.exists())
