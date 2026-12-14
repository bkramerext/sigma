"""Local-only setup checks; never contact a provider or print configuration values."""

from __future__ import annotations

import getpass
import os
import re
import stat
import sys
import warnings
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from sigma import local_gemini_config
from sigma.config_secrets import SecretConfigurationError, secret_value, validate_secret
from sigma.identity_email import normalize_email, valid_email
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
            "regular, readable and UTF-8. Google OAuth secrets must contain a single "
            "value without internal whitespace or repeated GOCSPX- prefixes.",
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


def gemini_configured() -> bool:
    return any(
        _value(name)
        for name in (
            "GOOGLE_GEMINI_OAUTH_CLIENT_ID",
            "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET",
            "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET_FILE",
            "SIGMA_GEMINI_VAULT_KEY_FILE",
        )
    )


def local_gemini_prerequisites() -> tuple[ConfigurationIssue, ...]:
    """Shared optional Gemini diagnostics, without auth DB writes or network I/O."""
    issues: list[ConfigurationIssue] = []
    for name in ("SIGMA_CLOUD_AUTH_ENABLED", "SIGMA_CLOUD_AUTH_LOCAL"):
        if not _enabled(name):
            issues.append(
                ConfigurationIssue(name, "Gemini requires verified local SIGMA identity.")
            )
    client = _value("GOOGLE_OIDC_CLIENT_ID")
    if not _GOOGLE_CLIENT.fullmatch(client):
        issues.append(
            ConfigurationIssue("GOOGLE_OIDC_CLIENT_ID", "Configure SIGMA Google sign-in.")
        )
    secret = _secret_issue("GOOGLE_OIDC_CLIENT_SECRET", required=True)
    if secret is not None:
        issues.append(secret)
    if not valid_email(_value("SIGMA_CLOUD_ADMIN_CONTACT_EMAIL")):
        issues.append(
            ConfigurationIssue("SIGMA_CLOUD_ADMIN_CONTACT_EMAIL", "Set the administrator email.")
        )
    try:
        origin = urlsplit(_value("SIGMA_CLOUD_PUBLIC_ORIGIN").rstrip("/"))
        if (
            origin.scheme != "http"
            or origin.hostname not in {"localhost", "127.0.0.1"}
            or origin.port is None
            or origin.path
            or origin.query
            or origin.fragment
            or origin.username
        ):
            raise ValueError
    except ValueError:
        issues.append(
            ConfigurationIssue("SIGMA_CLOUD_PUBLIC_ORIGIN", "Set the exact local loopback origin.")
        )
    root = Path(_value("SIGMA_CLOUD_AUTH_HOME"))
    if not root.is_absolute():
        issues.append(
            ConfigurationIssue("SIGMA_CLOUD_AUTH_HOME", "Set an owned private authentication root.")
        )
    if _enabled("SIGMA_LOCAL_AUTO_ADMIN"):
        issues.append(
            ConfigurationIssue("SIGMA_LOCAL_AUTO_ADMIN", "Gemini requires real Google sign-in.")
        )
    issues.extend(
        gemini_configuration_issues(
            identity_client_id=client, auth_root=root if root.is_absolute() else None, local=True
        )
    )
    return tuple(issues)


def configuration_issues() -> tuple[ConfigurationIssue, ...]:
    """Evaluate effective process configuration after loading checkout dotenv."""
    issues: list[ConfigurationIssue] = []
    storage = os.environ.get("SIGMA_STORAGE_BACKEND", "local").strip()
    persistent = storage.casefold() == "persistent_disk"
    if storage.casefold() not in {"local", "persistent_disk"}:
        issues.append(
            ConfigurationIssue("SIGMA_STORAGE_BACKEND", "Choose local or persistent_disk.")
        )
    auth = _enabled("SIGMA_CLOUD_AUTH_ENABLED") or persistent
    local = _enabled("SIGMA_CLOUD_AUTH_LOCAL")
    root = _value("SIGMA_CLOUD_AUTH_HOME")
    if persistent:
        try:
            candidate = Path(_value("SIGMA_STORAGE_ROOT")).expanduser()
            if not candidate.is_absolute() or candidate == Path(candidate.anchor):
                raise ValueError
            project_root = Path(os.environ.get("SIGMA_PROJECTS_ROOT", str(ROOT / "projects")))
            resolved = candidate.resolve()
            projects = project_root.expanduser().resolve()
            if (
                candidate.is_symlink()
                or resolved.is_relative_to(ROOT.resolve())
                or resolved.is_relative_to(projects)
                or projects.is_relative_to(resolved)
            ):
                raise ValueError
            existing = candidate if candidate.exists() else candidate.parent
            info = existing.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError
            for name, expected in (
                ("SIGMA_CLOUD_AUTH_HOME", resolved),
                ("SIGMA_CLOUD_WORKSPACES_ROOT", resolved / "workspaces"),
            ):
                supplied = _value(name)
                if supplied:
                    path = Path(supplied).expanduser()
                    if not path.is_absolute() or path.is_symlink() or path.resolve() != expected:
                        issues.append(
                            ConfigurationIssue(
                                name, "Use the private path derived from SIGMA_STORAGE_ROOT."
                            )
                        )
            root = root or str(resolved)
        except (OSError, RuntimeError, ValueError):
            issues.append(
                ConfigurationIssue(
                    "SIGMA_STORAGE_ROOT",
                    "Set an absolute private directory outside the checkout and project root, with an owned private parent if new.",
                )
            )
    for name in ("SIGMA_PROJECTS_ROOT", "SIGMA_CLOUD_WORKSPACES_ROOT", "SIGMA_AUTH_HOME"):
        if name not in os.environ:
            continue
        try:
            path = Path(_value(name)).expanduser()
            if not path.is_absolute() or path.is_symlink():
                raise ValueError
            if path.exists():
                info = path.stat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                    raise ValueError
                if name != "SIGMA_PROJECTS_ROOT" and info.st_mode & 0o077:
                    raise ValueError
            elif name == "SIGMA_PROJECTS_ROOT":
                raise ValueError
        except (OSError, ValueError):
            issues.append(
                ConfigurationIssue(
                    name, "Use an owned absolute directory; project root must already exist."
                )
            )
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
    oidc_required = (auth and not local) or oidc_configured or gemini_configured()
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
    if (
        (auth and not local) or oidc_configured or contact or gemini_configured()
    ) and not valid_email(contact):
        issues.append(
            ConfigurationIssue(
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL",
                "Set the designated administrator's email address.",
            )
        )
    if gemini_configured():
        issues.extend(
            gemini_configuration_issues(
                identity_client_id=_value("GOOGLE_OIDC_CLIENT_ID"),
                auth_root=Path(root) if root else Path.home() / ".sigma" / "local-cloud-auth",
                local=local or not auth,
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
    spend_window = _value("SIGMA_CLOUD_GLOBAL_SPEND_WINDOW").lower()
    if spend_window and spend_window not in {"cumulative", "calendar_month"}:
        issues.append(
            ConfigurationIssue(
                "SIGMA_CLOUD_GLOBAL_SPEND_WINDOW", "Choose cumulative or calendar_month."
            )
        )
    funding = os.environ.get("SIGMA_CLOUD_INFERENCE_PROVIDER", "chatgpt").strip()
    if funding not in {"chatgpt", "api_key"}:
        issues.append(
            ConfigurationIssue("SIGMA_CLOUD_INFERENCE_PROVIDER", "Choose chatgpt or api_key.")
        )
    sponsor = _value("SIGMA_CLOUD_SPONSOR_EMAIL")
    if (sponsor or (auth and not local and funding == "chatgpt")) and not re.fullmatch(
        r"[^\s@]+@[^\s@]+", sponsor
    ):
        issues.append(
            ConfigurationIssue(
                "SIGMA_CLOUD_SPONSOR_EMAIL", "Set the designated sponsored ChatGPT account email."
            )
        )
    secret = _secret_issue("SIGMA_CLOUD_OPENAI_API_KEY", required=auth and funding == "api_key")
    if secret is not None:
        issues.append(secret)
    port = _value("SIGMA_EMAIL_SMTP_PORT")
    if port:
        try:
            valid = 1 <= int(port) <= 65535
        except ValueError:
            valid = False
        if not valid:
            issues.append(
                ConfigurationIssue("SIGMA_EMAIL_SMTP_PORT", "Use a TCP port from 1 to 65535.")
            )
    # Optional mail integration remains disabled unless the operator configures it.
    for name in (
        "SIGMA_EMAIL_SMTP_PASSWORD_FILE",
        "SIGMA_GMAIL_TOKEN_FILE",
        "SIGMA_EMAIL_GMAIL_TOKEN_FILE",
        "SIGMA_INVITATION_GMAIL_TOKEN_FILE",
    ):
        if not _value(name):
            continue
        try:
            path = Path(_value(name))
            if not path.is_absolute():
                raise ValueError
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or not info.st_size:
                    raise ValueError
            finally:
                os.close(fd)
        except (OSError, ValueError):
            issues.append(
                ConfigurationIssue(
                    name, "Use an absolute readable nonempty regular credential file."
                )
            )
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
    ordinary_local = _value("SIGMA_STORAGE_BACKEND").casefold() != "persistent_disk" and (
        not _enabled("SIGMA_CLOUD_AUTH_ENABLED") or _enabled("SIGMA_CLOUD_AUTH_LOCAL")
    )
    if ordinary_local:
        gemini_issues = local_gemini_prerequisites()
        if gemini_issues:
            print(
                "SIGMA setup: Gemini unavailable (NOT READY); administrator prerequisites need attention."
            )
            for issue in gemini_issues:
                print(f"  {issue.variable}: {issue.remedy}")
            print("Gemini is optional for existing ChatGPT access. See docs/GEMINI_OAUTH.md.")
        else:
            print("SIGMA setup: Gemini configuration checks passed; live access not verified.")
    if issues:
        return False
    print(
        "SIGMA setup: base SIGMA configuration checks passed; provider access has not been tested."
    )
    return True


def prepare_local_setup(root: Path = ROOT) -> bool:
    """Interactive assistance for the ordinary launcher; no external service I/O."""
    try:
        load_local_config(root)
    except RuntimeError as exc:
        print(str(exc))
        return False
    if not local_gemini_config.ordinary_local():
        return validate_setup(root)
    # These are already supplied by the ordinary UI launcher. Do not persist
    # activation switches, or alter the standalone/hosted server contract.
    defaults = local_gemini_config.local_launch_defaults()
    for name, value in defaults.items():
        if name != "SIGMA_CLOUD_AUTH_HOME":
            os.environ[name] = value
        else:
            os.environ.setdefault(name, value)
    try:
        local_gemini_config.load_managed_config()
        external = {
            "GOOGLE_OIDC_CLIENT_ID",
            "GOOGLE_OIDC_CLIENT_SECRET",
            "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL",
            "GOOGLE_GEMINI_OAUTH_CLIENT_ID",
            "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET",
        }
        missing = {issue.variable for issue in local_gemini_prerequisites()}
        if not (missing & external):
            local_gemini_config.provision_key()
        elif sys.stdin.isatty() and sys.stdout.isatty() and not _enabled("CI"):
            try:
                answer = input("Set up Gemini? [Y/n] ").strip().casefold()
                if answer in {"", "y", "yes"}:
                    _assist_gemini(external, missing)
                else:
                    print("Gemini setup skipped. Existing ChatGPT access is unchanged.")
            except (EOFError, KeyboardInterrupt):
                print("\nGemini setup cancelled. Existing configuration is unchanged.")
    except (OSError, ValueError):
        print("Gemini NOT READY: protected OAuth configuration or vault key needs attention.")
        print(
            "Restore existing keys/credentials or fix private storage permissions; nothing is rotated."
        )
    return validate_setup(root)


def _assist_gemini(external: set[str], missing: set[str]) -> None:
    values: dict[str, str] = {}
    credentials: dict[str, str] = {}
    origin = local_gemini_config.LOCAL_ORIGIN
    print("Google Cloud console: https://console.cloud.google.com/auth/clients")
    print("Create Web application OAuth clients in TWO separate Google Cloud projects.")
    print(f"SIGMA sign-in redirect URI: {origin}/api/cloud-auth/callback")
    print(f"Gemini redirect URI: {origin}/api/ai/auth/callback/gemini")
    print("Configure consent and test users in Google Auth Platform for each application.")
    print("Existing credentials are retained. Enter a blank value to cancel.")
    for name in (
        "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL",
        "GOOGLE_OIDC_CLIENT_ID",
        "GOOGLE_OIDC_CLIENT_SECRET",
        "GOOGLE_GEMINI_OAUTH_CLIENT_ID",
        "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET",
    ):
        if name not in external or name not in missing:
            continue
        if name in os.environ or name + "_FILE" in os.environ:
            print(
                f"Existing {name} is invalid or empty; correct its original source and rerun setup."
            )
            return
        if name.endswith("_SECRET"):
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    value = getpass.getpass(f"{name}: ").strip()
            except getpass.GetPassWarning:
                print("Cannot hide secret input; rerun setup in a secure terminal.")
                return
        else:
            value = input(f"{name}: ").strip()
        if not value:
            print("Gemini setup cancelled. Existing configuration is unchanged.")
            return
        if name.endswith("_CLIENT_ID") and not _GOOGLE_CLIENT.fullmatch(value):
            print(f"Invalid {name}; use a Google Web application client ID.")
            return
        if name.endswith("_EMAIL"):
            try:
                value = normalize_email(value)
            except ValueError:
                print("Invalid administrator email.")
                return
        if name.endswith("_SECRET"):
            try:
                credentials[name] = validate_secret(name, value)
            except SecretConfigurationError:
                print(f"Invalid {name}: enter exactly one OAuth client secret. Nothing was saved.")
                return
        else:
            values[name] = value
    identity = values.get("GOOGLE_OIDC_CLIENT_ID", _value("GOOGLE_OIDC_CLIENT_ID"))
    gemini = values.get("GOOGLE_GEMINI_OAUTH_CLIENT_ID", _value("GOOGLE_GEMINI_OAUTH_CLIENT_ID"))
    if identity.split("-", 1)[0] == gemini.split("-", 1)[0]:
        print("Gemini and SIGMA sign-in require separate OAuth application projects.")
        return
    local_gemini_config.persist_credentials(values, credentials)
    local_gemini_config.provision_key()
