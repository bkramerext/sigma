"""Dotenv syntax, precedence, atomic rejection and credential-safe diagnostics."""

import os
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sigma.local_config import load_local_config
from sigma.setup_configuration import validate_setup

with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
    root = Path(temporary)
    load_local_config(root)  # Absent is normal.
    sentinel = root / "must-not-exist"
    key = "explicit-dummy-key-never-log"
    (root / ".env").write_text(
        f'\n# comment\nexport OPENAI_API_KEY="{key}"\nexport SIGMA_AI_ENABLED=1\n'
        "SINGLE='quoted # value'\nPLAIN=value # comment\nEMPTY=\n"
        f'EXEC="$(touch {sentinel})"\nBACKTICK="`touch {sentinel}`"\n'
        'LITERAL="${OPENAI_API_KEY}"\n',
        encoding="utf-8",
    )
    output = StringIO()
    with redirect_stdout(output), redirect_stderr(output):
        load_local_config(root)
    assert not output.getvalue() and not sentinel.exists()
    assert os.environ["OPENAI_API_KEY"] == key
    assert os.environ["SIGMA_AI_ENABLED"] == "1"
    assert os.environ["SINGLE"] == "quoted # value"
    assert os.environ["PLAIN"] == "value" and os.environ["EMPTY"] == ""
    assert os.environ["LITERAL"] == "${OPENAI_API_KEY}"
    os.environ["OPENAI_API_KEY"] = "explicit-environment-wins"
    os.environ["SIGMA_AI_ENABLED"] = "0"
    load_local_config(root)
    assert os.environ["OPENAI_API_KEY"] == "explicit-environment-wins"
    assert os.environ["SIGMA_AI_ENABLED"] == "0"
    for content in (f'NEW=value\nSECRET="{key}\n', "BARE_VARIABLE\n", "export =invalid\n"):
        (root / ".env").write_text(content)
        try:
            load_local_config(root)
            raise AssertionError("Malformed configuration accepted")
        except RuntimeError as exc:
            assert key not in str(exc) and "line" in str(exc)
        assert "NEW" not in os.environ
    (root / ".env").write_bytes(b"\xff")
    try:
        load_local_config(root)
        raise AssertionError("Invalid UTF-8 accepted")
    except RuntimeError as exc:
        assert "UTF-8" in str(exc)
    with patch("pathlib.Path.open", side_effect=PermissionError(key)):
        try:
            load_local_config(root)
            raise AssertionError("Unreadable file accepted")
        except RuntimeError as exc:
            assert key not in str(exc) and "permissions" in str(exc)
print(
    "PASS checkout dotenv syntax, missing file, environment precedence, no evaluation/expansion, atomic rejection and safe errors"
)

# Setup diagnostics use the same dotenv precedence and never print secrets.

with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
    root = Path(temporary)
    output = StringIO()
    with redirect_stdout(output):
        assert validate_setup(root)
    assert "provider access has not been tested" in output.getvalue()
    (root / ".env").write_text(
        "GOOGLE_GEMINI_OAUTH_CLIENT_ID=bad-client\n"
        "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET=synthetic-sentinel\n"
        "SIGMA_GEMINI_VAULT_KEY_FILE=relative-key\n"
        "SIGMA_CLOUD_USER_TOKEN_BUDGET=0\n"
        "SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD=NaN\n",
        encoding="utf-8",
    )
    output = StringIO()
    with redirect_stdout(output):
        assert not validate_setup(root)
    for name in (
        "GOOGLE_GEMINI_OAUTH_CLIENT_ID",
        "SIGMA_GEMINI_VAULT_KEY_FILE",
        "SIGMA_CLOUD_USER_TOKEN_BUDGET",
        "SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD",
    ):
        assert name in output.getvalue()
    assert "synthetic-sentinel" not in output.getvalue()

# Existing vault and opened key must meet the same ownership/mode rules as runtime.
with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
    root = Path(temporary)
    vault_root = root / "auth"
    vault_root.mkdir(mode=0o700)
    (vault_root / "gemini-vault").mkdir(mode=0o755)
    key_file = root / "key"
    key_file.write_bytes(b"k" * 32)
    key_file.chmod(0o644)
    os.environ.update(
        GOOGLE_GEMINI_OAUTH_CLIENT_ID="222-gemini.apps.googleusercontent.com",
        GOOGLE_GEMINI_OAUTH_CLIENT_SECRET="synthetic-secret",
        GOOGLE_OIDC_CLIENT_ID="111-signin.apps.googleusercontent.com",
        GOOGLE_OIDC_CLIENT_SECRET="synthetic-signin-secret",
        SIGMA_CLOUD_ADMIN_CONTACT_EMAIL="admin@example.invalid",
        SIGMA_GEMINI_VAULT_KEY_FILE=str(key_file),
        SIGMA_CLOUD_AUTH_HOME=str(vault_root),
    )
    output = StringIO()
    with redirect_stdout(output):
        assert not validate_setup(root)
    assert "SIGMA_CLOUD_AUTH_HOME" in output.getvalue()
    assert "SIGMA_GEMINI_VAULT_KEY_FILE" in output.getvalue()
    assert "synthetic-secret" not in output.getvalue()
    key_file.chmod(0o600)
    (vault_root / "gemini-vault").chmod(0o700)
    with redirect_stdout(StringIO()):
        assert validate_setup(root)
