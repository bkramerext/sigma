"""Dotenv syntax, precedence, atomic rejection and credential-safe diagnostics."""

import getpass
import os
import warnings
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sigma import cloud_auth
from sigma.local_config import load_local_config
from sigma.setup_configuration import (
    local_gemini_prerequisites,
    prepare_local_setup,
    validate_setup,
)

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
    assert "Gemini unavailable" in output.getvalue()
    for name in (
        "GOOGLE_GEMINI_OAUTH_CLIENT_ID",
        "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET",
        "SIGMA_GEMINI_VAULT_KEY_FILE",
    ):
        assert name in output.getvalue()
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
    os.environ.update(
        SIGMA_CLOUD_AUTH_ENABLED="1",
        SIGMA_CLOUD_AUTH_LOCAL="1",
        SIGMA_CLOUD_PUBLIC_ORIGIN="http://127.0.0.1:5173",
    )
    output = StringIO()
    with redirect_stdout(output):
        assert validate_setup(root)
    assert "Gemini configuration checks passed; live access not verified" in output.getvalue()
    assert "Gemini unavailable" not in output.getvalue()

# Existing optional settings are checked together; retired local activation is ignored.
with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
    root = Path(temporary)
    os.environ.update(
        SIGMA_STORAGE_BACKEND="invalid",
        SIGMA_PROJECTS_ROOT="relative",
        SIGMA_PROVIDER_REGISTRATION_ENABLED="obsolete",
        SIGMA_CLOUD_GLOBAL_SPEND_WINDOW="weekly",
        SIGMA_CLOUD_INFERENCE_PROVIDER="other",
        SIGMA_EMAIL_SMTP_PORT="70000",
        SIGMA_GMAIL_TOKEN_FILE="relative-secret-sentinel",
    )
    output = StringIO()
    with redirect_stdout(output):
        assert not validate_setup(root)
    for name in (
        "SIGMA_STORAGE_BACKEND",
        "SIGMA_PROJECTS_ROOT",
        "SIGMA_CLOUD_GLOBAL_SPEND_WINDOW",
        "SIGMA_CLOUD_INFERENCE_PROVIDER",
        "SIGMA_EMAIL_SMTP_PORT",
        "SIGMA_GMAIL_TOKEN_FILE",
    ):
        assert name in output.getvalue()
    assert "relative-secret-sentinel" not in output.getvalue()
    assert "SIGMA_PROVIDER_REGISTRATION_ENABLED" not in output.getvalue()

with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
    root = Path(temporary)
    storage = root / "private"
    storage.mkdir(mode=0o700)
    os.environ.update(
        SIGMA_STORAGE_BACKEND="persistent_disk",
        SIGMA_STORAGE_ROOT=str(storage),
        SIGMA_CLOUD_PUBLIC_ORIGIN="https://sigma.example.invalid",
        GOOGLE_OIDC_CLIENT_ID="111-signin.apps.googleusercontent.com",
        GOOGLE_OIDC_CLIENT_SECRET="synthetic-signin-secret",
        SIGMA_CLOUD_ADMIN_CONTACT_EMAIL="admin@example.invalid",
        SIGMA_CLOUD_SPONSOR_EMAIL="sponsor@example.invalid",
        SIGMA_CLOUD_USER_SPEND_CEILING_USD="15",
        SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD="100",
    )
    with redirect_stdout(StringIO()):
        assert validate_setup(root)
    assert not (storage / "access.sqlite3").exists()
    assert "SIGMA_CLOUD_AUTH_HOME" not in os.environ

# Assisted setup: default yes, skip, interrupt, noninteractive and restart parity.
with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
    root = Path(temporary)
    os.environ["SIGMA_CLOUD_AUTH_HOME"] = str(root / "auth")
    with (
        patch("sys.stdin.isatty", return_value=True),
        patch("sys.stdout.isatty", return_value=True),
        patch("builtins.input", side_effect=["n"]),
        redirect_stdout(StringIO()),
    ):
        assert prepare_local_setup(root)
    assert not (root / "auth").exists()
    with (
        patch("sys.stdin.isatty", return_value=True),
        patch("sys.stdout.isatty", return_value=True),
        patch("builtins.input", side_effect=KeyboardInterrupt),
        redirect_stdout(StringIO()),
    ):
        assert prepare_local_setup(root)
    assert not (root / "auth").exists()
    with (
        patch("sys.stdin.isatty", return_value=False),
        patch("builtins.input", side_effect=AssertionError("noninteractive prompt")),
        redirect_stdout(StringIO()),
    ):
        assert prepare_local_setup(root)
    assert not (root / "auth").exists()
    output = StringIO()
    with (
        redirect_stdout(output),
        patch("sys.stdin.isatty", return_value=True),
        patch("sys.stdout.isatty", return_value=True),
        patch(
            "builtins.input",
            side_effect=[
                "",
                "admin@example.invalid",
                "111-signin.apps.googleusercontent.com",
                "222-gemini.apps.googleusercontent.com",
            ],
        ),
        patch("getpass.getpass", side_effect=["private-identity", "private-gemini"]),
    ):
        assert prepare_local_setup(root)
    assert "private-identity" not in output.getvalue()
    assert "private-gemini" not in output.getvalue()
    assert "Gemini configuration checks passed" in output.getvalue()
    key = root / "auth" / "gemini-vault.key"
    original = key.read_bytes()
    assert len(original) == 32 and key.stat().st_mode & 0o777 == 0o600
    manifest = root / "auth" / "gemini-setup.json"
    assert manifest.stat().st_mode & 0o777 == 0o600
    with patch.dict(os.environ, {"SIGMA_CLOUD_AUTH_HOME": str(root / "auth")}, clear=True):
        load_local_config(root)
        assert (
            os.environ["GOOGLE_GEMINI_OAUTH_CLIENT_ID"] == "222-gemini.apps.googleusercontent.com"
        )
        assert (
            Path(os.environ["GOOGLE_GEMINI_OAUTH_CLIENT_SECRET_FILE"]).read_text()
            == "private-gemini"
        )
        with (
            patch("builtins.input", side_effect=AssertionError("repeat prompt")),
            redirect_stdout(StringIO()),
        ):
            assert prepare_local_setup(root)
        assert key.read_bytes() == original

# Invalid identity input must never be permanently published, and setup must
# diagnose precisely the same existing email values rejected by runtime.
for invalid in ("admin@localhost", "admin<foo>@example.com", "a" * 255 + "@example.com"):
    with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
        root = Path(temporary)
        os.environ["SIGMA_CLOUD_AUTH_HOME"] = str(root / "auth")
        output = StringIO()
        with (
            redirect_stdout(output),
            patch("sys.stdin.isatty", return_value=True),
            patch("sys.stdout.isatty", return_value=True),
            patch("builtins.input", side_effect=["", invalid]),
            patch("getpass.getpass", side_effect=AssertionError("invalid email accepted")),
        ):
            assert prepare_local_setup(root)
        assert "Invalid administrator email" in output.getvalue()
        assert not (root / "auth").exists()
        os.environ["SIGMA_CLOUD_ADMIN_CONTACT_EMAIL"] = invalid
        assert any(
            issue.variable == "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL"
            for issue in local_gemini_prerequisites()
        )
        with redirect_stdout(StringIO()):
            assert not validate_setup(root)
        try:
            cloud_auth._normalize_email(invalid)
            raise AssertionError("Runtime accepted invalid administrator email")
        except ValueError:
            pass


def _echo_fallback(*args):
    warnings.warn("Cannot disable terminal echo", getpass.GetPassWarning, stacklevel=2)
    raise AssertionError("Secret input must not fall back to echo")


with TemporaryDirectory() as temporary, patch.dict(os.environ, {}, clear=True):
    root = Path(temporary)
    os.environ["SIGMA_CLOUD_AUTH_HOME"] = str(root / "auth")
    output = StringIO()
    with (
        redirect_stdout(output),
        patch("sys.stdin.isatty", return_value=True),
        patch("sys.stdout.isatty", return_value=True),
        patch(
            "builtins.input",
            side_effect=["", "admin@example.invalid", "111-signin.apps.googleusercontent.com"],
        ),
        patch("getpass.getpass", side_effect=_echo_fallback),
    ):
        assert prepare_local_setup(root)
    assert "Cannot hide secret input" in output.getvalue()
    assert not (root / "auth").exists()
