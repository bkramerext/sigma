"""Local-only setup checks; never contact a provider or print configuration values."""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from sigma.config_secrets import SecretConfigurationError, secret_value
from sigma.local_config import load_local_config
from sigma.projects import ROOT

_GOOGLE_CLIENT = re.compile(r"([0-9]+)-[A-Za-z0-9_-]+\.apps\.googleusercontent\.com")


@dataclass(frozen=True)
class ConfigurationIssue:
    variable: str
    remedy: str


def _value(name: str) -> str:
    return os.environ.get(name, "").strip()


def _enabled(name: str) -> bool:
    return _value(name).lower() in {"1", "true", "yes"}


def _secret_issue(name: str, *, required: bool) -> ConfigurationIssue | None:
    try:
        value = secret_value(name)
    except SecretConfigurationError:
        return ConfigurationIssue(
            name,
            f"Use either {name} or {name}_FILE, not both; a file must be absolute, "
            "regular, readable and UTF-8.",
        )
    if required and not value:
        return ConfigurationIssue(
            name, f"Configure the OAuth/API secret or its {name}_FILE variant."
        )
    return None


def gemini_configuration_issues(
    *, identity_client_id: str | None, auth_root: Path | None, local: bool
) -> tuple[ConfigurationIssue, ...]:
    """Administrator prerequisites only; not Google grant or model eligibility."""
    issues: list[ConfigurationIssue] = []
    client = _GOOGLE_CLIENT.fullmatch(_value("GOOGLE_GEMINI_OAUTH_CLIENT_ID"))
    if client is None or client.group(1) == (identity_client_id or "").split("-", 1)[0]:
        issues.append(
            ConfigurationIssue(
                "GOOGLE_GEMINI_OAUTH_CLIENT_ID",
                "Use a valid Google web OAuth client in a separate application project from SIGMA sign-in.",
            )
        )
    secret = _secret_issue("GOOGLE_GEMINI_OAUTH_CLIENT_SECRET", required=True)
    if secret is not None:
        issues.append(secret)
    if auth_root is not None:
        try:
            if not auth_root.is_absolute():
                raise ValueError
            for path, exact in ((auth_root, False), (auth_root / "gemini-vault", True)):
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    continue
                if (
                    not stat.S_ISDIR(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077
                    or (exact and stat.S_IMODE(info.st_mode) != 0o700)
                ):
                    raise ValueError
        except (OSError, ValueError):
            issues.append(
                ConfigurationIssue(
                    "SIGMA_CLOUD_AUTH_HOME",
                    "Use a private directory owned by the SIGMA process; Gemini vault mode must be 0700.",
                )
            )
    key = Path(_value("SIGMA_GEMINI_VAULT_KEY_FILE"))
    try:
        if not key.is_absolute() or (
            auth_root is not None
            and key.resolve().is_relative_to((auth_root / "gemini-vault").resolve())
        ):
            raise ValueError
        fd = os.open(key, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid not in (0, os.geteuid())
                or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_size != 32
                or len(stream.read(33)) != 32
            ):
                raise ValueError
    except (OSError, ValueError):
        issues.append(
            ConfigurationIssue(
                "SIGMA_GEMINI_VAULT_KEY_FILE",
                "Use an absolute path to a readable 32-byte binary key, mode 0600, outside the vault.",
            )
        )
    if not local and _value("SIGMA_GEMINI_CALLBACK_LOGGING_VERIFIED") != "1":
        issues.append(
            ConfigurationIssue(
                "SIGMA_GEMINI_CALLBACK_LOGGING_VERIFIED",
                "Hosted OAuth requires independently verified callback log redaction before operator opt-in.",
            )
        )
    return tuple(issues)


def configuration_issues() -> tuple[ConfigurationIssue, ...]:
    """Evaluate effective process configuration after loading checkout dotenv."""
    issues: list[ConfigurationIssue] = []
    auth = _enabled("SIGMA_CLOUD_AUTH_ENABLED")
    local = _enabled("SIGMA_CLOUD_AUTH_LOCAL")
    root = _value("SIGMA_CLOUD_AUTH_HOME")
    if auth:
        origin = _value("SIGMA_CLOUD_PUBLIC_ORIGIN")
        try:
            parsed = urlsplit(origin.rstrip("/"))
            valid_origin = (
                bool(parsed.hostname)
                and not (parsed.path or parsed.query or parsed.fragment or parsed.username)
                and (
                    (
                        local
                        and parsed.scheme == "http"
                        and parsed.hostname in {"localhost", "127.0.0.1"}
                        and parsed.port is not None
                    )
                    or (not local and parsed.scheme == "https")
                )
            )
        except ValueError:
            valid_origin = False
        if not valid_origin:
            issues.append(
                ConfigurationIssue(
                    "SIGMA_CLOUD_PUBLIC_ORIGIN",
                    "Set the exact HTTPS origin (or loopback HTTP with port in local auth mode).",
                )
            )
        try:
            path = Path(root)
            if not root or not path.is_absolute():
                raise ValueError
            for entry, directory in ((path, True), (path / "access.sqlite3", False)):
                try:
                    info = entry.lstat()
                except FileNotFoundError:
                    continue
                if (
                    not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
                    or info.st_uid != os.getuid()
                    or info.st_mode & 0o077
                ):
                    raise ValueError
        except (OSError, ValueError):
            issues.append(
                ConfigurationIssue(
                    "SIGMA_CLOUD_AUTH_HOME",
                    "Set an absolute path to private authentication storage owned by SIGMA.",
                )
            )
    # Local sign-in is optional; partial OAuth configuration is not.
    oidc_configured = any(
        _value(name)
        for name in (
            "GOOGLE_OIDC_CLIENT_ID",
            "GOOGLE_OIDC_CLIENT_SECRET",
            "GOOGLE_OIDC_CLIENT_SECRET_FILE",
        )
    )
    oidc_required = (auth and not local) or oidc_configured
    if oidc_required and not _GOOGLE_CLIENT.fullmatch(_value("GOOGLE_OIDC_CLIENT_ID")):
        issues.append(
            ConfigurationIssue(
                "GOOGLE_OIDC_CLIENT_ID",
                "Set the Google web OAuth client ID for SIGMA sign-in.",
            )
        )
    secret = _secret_issue("GOOGLE_OIDC_CLIENT_SECRET", required=oidc_required)
    if secret is not None:
        issues.append(secret)
    contact = _value("SIGMA_CLOUD_ADMIN_CONTACT_EMAIL")
    if ((auth and not local) or oidc_configured or contact) and (
        not re.fullmatch(r"[^\s@]+@[^\s@]+", contact)
    ):
        issues.append(
            ConfigurationIssue(
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL",
                "Set the designated administrator's email address.",
            )
        )
    gemini_configured = any(
        _value(name)
        for name in (
            "GOOGLE_GEMINI_OAUTH_CLIENT_ID",
            "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET",
            "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET_FILE",
            "SIGMA_GEMINI_VAULT_KEY_FILE",
        )
    )
    if gemini_configured:
        issues.extend(
            gemini_configuration_issues(
                identity_client_id=_value("GOOGLE_OIDC_CLIENT_ID"),
                auth_root=Path(root) if root else Path.home() / ".sigma" / "local-cloud-auth",
                local=local or not auth,
            )
        )
        if not oidc_configured:
            issues.append(
                ConfigurationIssue(
                    "GOOGLE_OIDC_CLIENT_ID",
                    "Gemini requires separate, verified SIGMA Google sign-in.",
                )
            )
    for name in (
        "SIGMA_CLOUD_USER_MAX_CONCURRENT",
        "SIGMA_CLOUD_GLOBAL_MAX_CONCURRENT",
        "SIGMA_CLOUD_USER_MAX_QUEUED",
        "SIGMA_CLOUD_GLOBAL_MAX_QUEUED",
        "SIGMA_CLOUD_USER_TOKEN_BUDGET",
    ):
        if name not in os.environ:
            continue
        try:
            valid = 1 <= int(os.environ[name]) <= 1_000_000_000
        except ValueError:
            valid = False
        if not valid:
            issues.append(
                ConfigurationIssue(name, "Use a positive integer from 1 to 1,000,000,000.")
            )
    for name, limit in (
        ("SIGMA_CLOUD_USER_SPEND_CEILING_USD", Decimal(15)),
        ("SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD", Decimal(1000)),
    ):
        if name not in os.environ and not (auth and not local):
            continue
        try:
            value = Decimal(_value(name))
            valid = value.is_finite() and Decimal("0.01") <= value <= limit
        except InvalidOperation:
            valid = False
        if not valid:
            issues.append(ConfigurationIssue(name, f"Set a USD amount from 0.01 to {limit}."))
    for name in ("SIGMA_CLOUD_OPENAI_API_KEY",):
        secret = _secret_issue(name, required=False)
        if secret is not None:
            issues.append(secret)
    return tuple(issues)


def validate_setup(root: Path = ROOT) -> bool:
    try:
        load_local_config(root)
    except RuntimeError as exc:
        # load_local_config emits fixed text and line numbers only.
        print(str(exc))
        return False
    issues = configuration_issues()
    if issues:
        print("SIGMA setup: configuration needs attention.")
        for issue in issues:
            print(f"  {issue.variable}: {issue.remedy}")
        print("Set these in the launching environment or checkout .env, then retry ./sigma setup.")
        return False
    print("SIGMA setup: local configuration checks passed; provider access has not been tested.")
    return True
