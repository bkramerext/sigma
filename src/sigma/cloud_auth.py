"""Opt-in Google OIDC access control for hosted SIGMA deployments.

Cloud identity is deliberately separate from the local ChatGPT authorization store.
The SQLite database contains only access rules, OAuth flow state, and hashed sessions.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
from contextvars import ContextVar
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path
from threading import Lock
from typing import Any, Literal
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from sigma import login_sessions
from sigma.config_secrets import SecretConfigurationError, secret_value
from sigma.identity_email import normalize_email

router = APIRouter(prefix="/api/cloud-auth", tags=["cloud-auth"])
SESSION_COOKIE = "__Host-sigma_session"
GUEST_COOKIE = "__Host-sigma_guest"
FLOW_COOKIE = "__Host-sigma_oidc_flow"
INVITE_INTENT_COOKIE = "__Host-sigma_invite_intent"
DENIED_COOKIE = "__Host-sigma_denied"
FEEDBACK_RATE_COOKIE = "__Host-sigma_feedback_rate"
SESSION_SECONDS = login_sessions.LEGACY_SECONDS
FLOW_SECONDS = 5 * 60
DENIED_SECONDS = 10 * 60
FEEDBACK_RATE_SECONDS = 24 * 60 * 60
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
DISCOVERY_URL = "https://accounts.google.com/.well-known/openid-configuration"
GOOGLE_OIDC_CACHE_SECONDS = 3600
_DOMAIN = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_SCHEMA_LOCK = Lock()
_SCHEMA_READY: set[tuple[str, int, int]] = set()
_GOOGLE_OIDC_CACHE: tuple[float, str, jwt.PyJWKSet] | None = None
_GOOGLE_OIDC_CACHE_LOCK = Lock()


@dataclass(frozen=True)
class Config:
    enabled: bool
    client_id: str | None
    client_secret: str | None
    origin: str | None
    admin_contact_email: str | None
    database: Path | None
    error: str | None
    local: bool = False


def _local_mode() -> bool:
    return os.environ.get("SIGMA_CLOUD_AUTH_LOCAL", "").strip().casefold() in {"1", "true", "yes"}


def _cookie_name(name: str, cfg: Config) -> str:
    return name.removeprefix("__Host-") if cfg.local else name


_WINDOW_ID = re.compile(r"^[a-f0-9]{32}$")


def _window_id(request: Request) -> str | None:
    # Browser-proxy ESM modules and WebSockets cannot inherit fetch headers
    # or query strings from their parent document. Keep each asset bound to the
    # same Google window by using its immutable URL path prefix instead.
    prefix = "/api/ai/personal-browser/window/"
    path = request.url.path
    if path.startswith(prefix):
        identifier = path[len(prefix) :].split("/", 1)[0]
        if identifier != "unscoped":
            return identifier if _WINDOW_ID.fullmatch(identifier) else None
        return None
    value = request.headers.get("x-sigma-window") or request.query_params.get("sigma_window")
    return value if value and _WINDOW_ID.fullmatch(value) else None


def _session_cookie_name(cfg: Config, window_id: str | None) -> str:
    name = _cookie_name(SESSION_COOKIE, cfg)
    return f"{name}_{window_id}" if window_id else name


def _proof_cookie_name(cfg: Config, raw: str) -> str:
    return _cookie_name(SESSION_COOKIE, cfg) + "_proof_" + login_sessions.selector_hash(raw)


def _window_session(request: Request, cfg: Config, window_id: str | None) -> str | None:
    selector = request.cookies.get(_session_cookie_name(cfg, window_id))
    if not selector or len(selector) > 128:
        return selector
    proof = request.cookies.get(_proof_cookie_name(cfg, selector))
    return f"{selector}.{proof}" if proof else selector


def _raw_session(request: Request, cfg: Config) -> str | None:
    return _window_session(request, cfg, _window_id(request))


def _provider_session_generation(raw: str) -> str:
    """Opaque epoch for an already verified browser binding, not a credential."""
    selector, _ = login_sessions.parts(raw)
    return hashlib.sha256(("sigma-provider-session-v1:" + selector).encode()).hexdigest()


def verified_provider_session_generation(raw: str | None) -> str | None:
    """Verify the actual cookie proof before exposing the stable session epoch."""
    principal = resolve_session(raw)
    if (
        not raw
        or principal is None
        or principal.subject.startswith(("local-admin:", "mock:"))
        or account_role(principal) not in {"member", "admin"}
    ):
        return None
    return _provider_session_generation(raw)


def _clear_session_proof(response: Response, cfg: Config, raw: str | None) -> None:
    if raw:
        response.delete_cookie(_proof_cookie_name(cfg, raw), **_cookie_options(cfg, SESSION_COOKIE))


def _clear_orphaned_proofs(request: Request, response: Response, cfg: Config) -> None:
    """Clear only proofs without a selector in this cookie snapshot.

    A delayed response cannot delete another account's freshly issued proof:
    selectors are independently random and never reused. Limit cleanup per
    response; remaining orphan cookies expire at their original absolute limit.
    """
    name = _cookie_name(SESSION_COOKIE, cfg)
    prefix = name + "_proof_"
    selectors = {
        login_sessions.selector_hash(value)
        for key, value in request.cookies.items()
        if key == name or re.fullmatch(re.escape(name) + r"_[a-f0-9]{32}", key)
    }
    orphaned = [
        key
        for key in request.cookies
        if key.startswith(prefix)
        and re.fullmatch(r"[a-f0-9]{64}", key[len(prefix) :])
        and key[len(prefix) :] not in selectors
    ]
    for key in orphaned[:16]:
        response.delete_cookie(key, **_cookie_options(cfg, SESSION_COOKIE))


def _clear_window_session(response: Response, cfg: Config, window_id: str | None) -> None:
    response.delete_cookie(
        _session_cookie_name(cfg, window_id), **_cookie_options(cfg, SESSION_COOKIE)
    )


def _cookie_options(cfg: Config, name: str, *, max_age: int | None = None) -> dict[str, Any]:
    options: dict[str, Any] = {
        "path": "/",
        "secure": not cfg.local,
        "httponly": True,
        "samesite": "lax",
    }
    if max_age is not None:
        options["max_age"] = max_age
    return options


def _clear_cookie(response: Response, cfg: Config, name: str) -> None:
    response.delete_cookie(_cookie_name(name, cfg), **_cookie_options(cfg, name))


@dataclass(frozen=True)
class Principal:
    subject: str
    email: str
    role: str

    def public(self) -> dict[str, str]:
        return {"email": self.email, "role": self.role}


_CURRENT_PRINCIPAL: ContextVar[Principal | None] = ContextVar(
    "sigma_cloud_auth_principal", default=None
)


def current_principal() -> Principal | None:
    """Return the verified account bound to this request or its async worker."""
    return _CURRENT_PRINCIPAL.get()


def local_sponsored_principal(*, require_selected: bool = True) -> Principal | None:
    """Return the eligible local account, optionally requiring its sponsored choice."""
    cfg = config()
    principal = current_principal()
    if not cfg.local or principal is None:
        return None
    try:
        account = _persist_user_state(cfg, principal)
        if not account["sponsorship"]["eligible"]:
            return None
        if require_selected and model_access_for_subject(principal.subject) != "sponsored":
            return None
    except (OSError, RuntimeError, sqlite3.Error):
        return None
    return principal


def _normalize_email(value: str) -> str:
    return normalize_email(value)


def _normalize_domain(value: str) -> str:
    normalized = value.strip().casefold().removesuffix(".")
    if not _DOMAIN.fullmatch(normalized):
        raise ValueError("Enter an exact email domain, such as example.org.")
    return normalized


def config() -> Config:
    enabled = os.environ.get("SIGMA_CLOUD_AUTH_ENABLED", "").strip().lower() in {"1", "true", "yes"}
    local = enabled and _local_mode()
    if not enabled:
        return Config(False, None, None, None, None, None, None, False)
    client_id = os.environ.get("GOOGLE_OIDC_CLIENT_ID", "").strip() or None
    secret_error = False
    try:
        client_secret = secret_value("GOOGLE_OIDC_CLIENT_SECRET")
    except SecretConfigurationError:
        client_secret = None
        secret_error = True
    origin = os.environ.get("SIGMA_CLOUD_PUBLIC_ORIGIN", "").strip().rstrip("/") or None
    admin_contact = os.environ.get("SIGMA_CLOUD_ADMIN_CONTACT_EMAIL", "").strip()
    root = os.environ.get("SIGMA_CLOUD_AUTH_HOME", "").strip()
    error = "Cloud authentication secret configuration is invalid." if secret_error else None
    if (
        not origin
        or not root
        or (not local and (not client_id or not client_secret or not admin_contact))
    ):
        error = "Cloud authentication is enabled but required configuration is missing."
    parsed = urlsplit(origin or "")
    try:
        local_origin = (
            local
            and parsed.scheme == "http"
            and parsed.hostname in {"127.0.0.1", "localhost"}
            and parsed.port is not None
            and parsed.path == ""
            and not parsed.query
            and not parsed.fragment
            and not parsed.username
        )
    except ValueError:
        local_origin = False
    if not error and (
        (local and not local_origin)
        or (not local and parsed.scheme != "https")
        or not parsed.hostname
        or parsed.path
        or parsed.query
        or parsed.fragment
        or parsed.username
    ):
        error = "Cloud public origin must be an exact HTTPS origin."
    database = None
    if not error:
        try:
            admin_contact = _normalize_email(admin_contact) if admin_contact else None
            path = Path(root)
            if not path.is_absolute():
                raise ValueError
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            stat = path.lstat()
            if path.is_symlink() or stat.st_uid != os.getuid() or stat.st_mode & 0o077:
                raise ValueError
            database = path / "access.sqlite3"
            if database.is_symlink():
                raise ValueError
            if database.exists():
                db_stat = database.lstat()
                if (
                    database.is_symlink()
                    or db_stat.st_uid != os.getuid()
                    or db_stat.st_mode & 0o077
                ):
                    raise ValueError
            with _SCHEMA_LOCK:
                current = database.stat() if database.exists() else None
                marker = (str(database), current.st_dev, current.st_ino) if current else None
                if not marker or marker not in _SCHEMA_READY:
                    _initialize(database)
                    current = database.stat()
                    _SCHEMA_READY.add((str(database), current.st_dev, current.st_ino))
        except (OSError, sqlite3.Error, ValueError):
            error = "Cloud authentication storage or admin configuration is invalid."
    return Config(
        True,
        client_id,
        client_secret,
        origin,
        admin_contact or None,
        database,
        error,
        local,
    )


async def _google_oidc_keys(
    client: httpx.AsyncClient, *, force_refresh: bool = False
) -> jwt.PyJWKSet:
    """Fetch validated Google signing keys, retrying safe reads on transient errors.

    Metadata is loaded before exchanging Google's one-time authorization code,
    so a cold-start network hiccup cannot strand an otherwise valid sign-in.
    """
    global _GOOGLE_OIDC_CACHE
    with _GOOGLE_OIDC_CACHE_LOCK:
        cached = _GOOGLE_OIDC_CACHE
    if not force_refresh and cached is not None and cached[0] > time.monotonic():
        return cached[2]

    async def get_with_retry(url: str) -> httpx.Response:
        delays = (0.0, 0.2, 0.6)
        for attempt, delay in enumerate(delays):
            if delay:
                await asyncio.sleep(delay)
            try:
                response = await client.get(url)
                response.raise_for_status()
                return response
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 429 and exc.response.status_code < 500:
                    raise
                if attempt == len(delays) - 1:
                    raise
            except httpx.TransportError:
                if attempt == len(delays) - 1:
                    raise
        raise RuntimeError("Google OIDC metadata request failed")

    discovery_response = await get_with_retry(DISCOVERY_URL)
    discovery = discovery_response.json()
    if (
        not isinstance(discovery, dict)
        or discovery.get("issuer") != "https://accounts.google.com"
        or not isinstance(discovery.get("jwks_uri"), str)
        or not discovery["jwks_uri"].startswith("https://www.googleapis.com/")
    ):
        raise ValueError("Invalid OIDC discovery")
    jwks_response = await get_with_retry(discovery["jwks_uri"])
    if len(jwks_response.content) > 256_000:
        raise ValueError("Oversized JWKS")
    jwks_data = jwks_response.json()
    if not isinstance(jwks_data, dict) or not isinstance(jwks_data.get("keys"), list):
        raise TypeError("Invalid Google JWKS")
    jwks = jwt.PyJWKSet.from_dict(jwks_data)
    with _GOOGLE_OIDC_CACHE_LOCK:
        _GOOGLE_OIDC_CACHE = (
            time.monotonic() + GOOGLE_OIDC_CACHE_SECONDS,
            discovery["jwks_uri"],
            jwks,
        )
    return jwks


def _google_signing_key_from_set(jwks: jwt.PyJWKSet, id_token: str) -> Any:
    key_id = jwt.get_unverified_header(id_token).get("kid")
    matches = [
        key
        for key in jwks.keys
        if key.key_id == key_id and key.algorithm_name == "RS256" and key.public_key_use == "sig"
    ]
    if len(matches) == 1:
        return matches[0].key
    raise ValueError("Unknown signing key")


def _connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(
        path, timeout=5, isolation_level="IMMEDIATE", factory=_ClosingConnection
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA busy_timeout=5000")
    return connection


class _ClosingConnection(sqlite3.Connection):
    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def _initialize(path: Path) -> None:
    existed = path.exists()
    with _connect(path) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS grants (
                kind TEXT NOT NULL CHECK(kind IN ('email','domain')),
                value TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('member','admin')),
                active INTEGER NOT NULL CHECK(active IN (0,1)),
                updated_at INTEGER NOT NULL,
                allowance_usd REAL,
                PRIMARY KEY(kind,value)
            );
            CREATE TABLE IF NOT EXISTS bootstrap_subject (
                email TEXT PRIMARY KEY,
                subject TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS contact_admin_subject (
                email TEXT PRIMARY KEY,
                subject TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                subject TEXT NOT NULL,
                email TEXT NOT NULL,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS identities (
                subject TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS user_state (
                subject TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('member','admin')),
                access_active INTEGER NOT NULL CHECK(access_active IN (0,1)),
                workspace_id TEXT,
                sponsorship_eligible INTEGER NOT NULL CHECK(sponsorship_eligible IN (0,1)),
                model_access TEXT NOT NULL CHECK(model_access IN ('personal','sponsored')),
                model_access_selected INTEGER NOT NULL DEFAULT 0
                    CHECK(model_access_selected IN (0,1)),
                model_connection_status TEXT NOT NULL DEFAULT 'checking'
                    CHECK(model_connection_status IN ('checking','connected','unconfigured','disconnected','unauthorized','forbidden','limited','unavailable','invalid_response','reauth_required')),
                model_access_explicit INTEGER NOT NULL DEFAULT 0
                    CHECK(model_access_explicit IN (0,1)),
                invitation_welcome_pending INTEGER NOT NULL DEFAULT 0
                    CHECK(invitation_welcome_pending IN (0,1)),
                updated_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS personal_authorizations (
                subject TEXT PRIMARY KEY,
                authorized_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS flows (
                state_hash TEXT PRIMARY KEY,
                nonce TEXT NOT NULL,
                verifier TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                return_to TEXT,
                window_id TEXT
            );
            CREATE TABLE IF NOT EXISTS denied_access (
                token_hash TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                subject TEXT,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invitation_requests (
                subject TEXT PRIMARY KEY,
                email TEXT NOT NULL,
                requested_at INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','sending','notified','reviewed','declined')),
                notification_error TEXT,
                notification_started_at INTEGER,
                request_type TEXT NOT NULL DEFAULT 'invitation' CHECK(request_type IN ('invitation','reload'))
            );
            CREATE TABLE IF NOT EXISTS feedback_requests (
                id TEXT PRIMARY KEY,
                subject TEXT,
                account_email TEXT,
                contact_email TEXT,
                message TEXT NOT NULL,
                submitted_at INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('new','reviewed','closed'))
            );
            CREATE TABLE IF NOT EXISTS feedback_rate_limits (
                key_hash TEXT PRIMARY KEY,
                window_started_at INTEGER NOT NULL,
                request_count INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS progress_email_preferences (
                subject TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 0 CHECK(enabled IN (0,1))
            );
            CREATE TABLE IF NOT EXISTS progress_email_jobs (
                job_id TEXT PRIMARY KEY,
                subject TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS progress_email_dispatches (
                subject TEXT NOT NULL,
                event_hash TEXT NOT NULL,
                state TEXT NOT NULL
                    CHECK(state IN ('pending','sending','sent','unknown','failed','cancelled')),
                event TEXT NOT NULL,
                project_title TEXT NOT NULL,
                number INTEGER NOT NULL,
                path TEXT NOT NULL,
                session_id TEXT,
                paper_id TEXT,
                incomplete INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                retry_after INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(subject, event_hash)
            );
            CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY,
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                kind TEXT NOT NULL,
                value TEXT NOT NULL,
                at INTEGER NOT NULL
            );
        """)
        login_sessions.initialize(db)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(grants)")}
        if "allowance_usd" not in columns:
            db.execute("ALTER TABLE grants ADD COLUMN allowance_usd REAL")
        user_state_columns = {row["name"] for row in db.execute("PRAGMA table_info(user_state)")}
        if "model_access_explicit" not in user_state_columns:
            db.execute(
                "ALTER TABLE user_state ADD COLUMN model_access_explicit INTEGER NOT NULL DEFAULT 0 CHECK(model_access_explicit IN (0,1))"
            )
        if "invitation_welcome_pending" not in user_state_columns:
            db.execute(
                "ALTER TABLE user_state ADD COLUMN invitation_welcome_pending INTEGER NOT NULL DEFAULT 0 CHECK(invitation_welcome_pending IN (0,1))"
            )
        if "model_access_selected" not in user_state_columns:
            db.execute(
                "ALTER TABLE user_state ADD COLUMN model_access_selected INTEGER NOT NULL DEFAULT 0 CHECK(model_access_selected IN (0,1))"
            )
            if "model_access_explicit" in user_state_columns:
                db.execute("UPDATE user_state SET model_access_selected=model_access_explicit")
        denied_columns = {row["name"] for row in db.execute("PRAGMA table_info(denied_access)")}
        if "subject" not in denied_columns:
            db.execute("ALTER TABLE denied_access ADD COLUMN subject TEXT")
        request_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(invitation_requests)")
        }
        if "notification_started_at" not in request_columns:
            db.execute("ALTER TABLE invitation_requests ADD COLUMN notification_started_at INTEGER")
        if "request_type" not in request_columns:
            db.execute(
                "ALTER TABLE invitation_requests ADD COLUMN request_type TEXT NOT NULL DEFAULT 'invitation' CHECK(request_type IN ('invitation','reload'))"
            )
        feedback_columns = {
            row["name"] for row in db.execute("PRAGMA table_info(feedback_requests)")
        }
        if "notification_error" not in feedback_columns:
            db.execute("ALTER TABLE feedback_requests ADD COLUMN notification_error TEXT")
        flow_columns = {row["name"] for row in db.execute("PRAGMA table_info(flows)")}
        if "return_to" not in flow_columns:
            db.execute("ALTER TABLE flows ADD COLUMN return_to TEXT")
        if "window_id" not in flow_columns:
            db.execute("ALTER TABLE flows ADD COLUMN window_id TEXT")
        # Remove legacy inactive grants. Audit and usage history are separate.
        db.execute("DELETE FROM grants WHERE active=0")
    if not existed:
        path.chmod(0o600)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _now() -> int:
    return int(time.time())


def _db(cfg: Config) -> sqlite3.Connection:
    if not cfg.database:
        raise RuntimeError("Cloud authentication is not configured.")
    return _connect(cfg.database)


def _authorization(cfg: Config, subject: str, email: str) -> str | None:
    with _db(cfg) as db:
        return _authorization_in_db(db, cfg, subject, email)


def _authorization_in_db(
    db: sqlite3.Connection, cfg: Config, subject: str, email: str
) -> str | None:
    # Evaluate the original, subject-bound bootstrap identity first. Changing
    # the administrator contact must not revoke an established administrator.
    bootstrap_email = _bootstrap_admin_email(db, cfg)
    bound = db.execute(
        "SELECT subject FROM bootstrap_subject WHERE email=?", (bootstrap_email,)
    ).fetchone()
    if bound:
        if bound["subject"] == subject and email == bootstrap_email:
            return "admin"
        if email == bootstrap_email:
            return None
    elif bootstrap_email and email == bootstrap_email:
        db.execute("INSERT INTO bootstrap_subject(email,subject) VALUES(?,?)", (email, subject))
        return "admin"
    # A subsequently configured contact is also an administrator. Pin the
    # verified subject so a different Google identity cannot claim that email.
    if cfg.admin_contact_email and email == cfg.admin_contact_email:
        contact = db.execute(
            "SELECT subject FROM contact_admin_subject WHERE email=?", (email,)
        ).fetchone()
        if contact is not None:
            return "admin" if contact["subject"] == subject else None
        try:
            db.execute(
                "INSERT INTO contact_admin_subject(email,subject) VALUES(?,?)",
                (email, subject),
            )
        except sqlite3.IntegrityError:
            return None
        return "admin"
    explicit = db.execute(
        "SELECT role,active FROM grants WHERE kind='email' AND value=?", (email,)
    ).fetchone()
    if explicit and explicit["active"]:
        return explicit["role"]
    domain = email.rsplit("@", 1)[1]
    allowed = db.execute(
        "SELECT role,active FROM grants WHERE kind='domain' AND value=?", (domain,)
    ).fetchone()
    return allowed["role"] if allowed and allowed["active"] else None


def _materialize_domain_member(db: sqlite3.Connection, subject: str, email: str) -> bool:
    """Materialize a verified domain member as an individual authorization.

    Only active individual grants take precedence. Remove is not a ban.
    """
    if not subject or subject.startswith("legacy-denied:"):
        return False
    domain = email.rsplit("@", 1)[1]
    # Authenticated requests must avoid redundant domain grant DML.
    domain_grant = db.execute(
        "SELECT 1 FROM grants WHERE kind='domain' AND value=? AND role='member' AND active=1",
        (domain,),
    ).fetchone()
    if domain_grant is None:
        return False
    personal_grant = db.execute(
        "SELECT active FROM grants WHERE kind='email' AND value=?", (email,)
    ).fetchone()
    if personal_grant is not None and personal_grant["active"]:
        return False
    now = _now()
    if personal_grant is not None:
        # Only a live domain grant may supersede a historical revocation.
        db.execute("DELETE FROM grants WHERE kind='email' AND value=? AND active=0", (email,))
    inserted = db.execute(
        "INSERT INTO grants(kind,value,role,active,updated_at,allowance_usd) "
        "SELECT 'email',?,'member',1,?,d.allowance_usd FROM grants AS d "
        "WHERE d.kind='domain' AND d.value=? AND d.role='member' AND d.active=1 "
        "AND NOT EXISTS(SELECT 1 FROM grants AS e WHERE e.kind='email' AND e.value=?) "
        "ON CONFLICT(kind,value) DO NOTHING",
        (email, now, domain, email),
    )
    if inserted.rowcount != 1:
        return False
    db.execute(
        "INSERT INTO identities(subject,email,updated_at) VALUES(?,?,?) "
        "ON CONFLICT(subject) DO UPDATE SET email=excluded.email,updated_at=excluded.updated_at",
        (subject, email, now),
    )
    db.execute(
        "INSERT INTO invitation_requests(subject,email,requested_at,status,request_type) "
        "VALUES(?,?,?,'reviewed','invitation') "
        "ON CONFLICT(subject) DO UPDATE SET email=excluded.email,status='reviewed',"
        "request_type='invitation',notification_started_at=NULL,notification_error=NULL "
        "WHERE invitation_requests.request_type='invitation'",
        (subject, email, now),
    )
    db.execute(
        "INSERT INTO audit(actor,action,kind,value,at) VALUES(?,?,?,?,?)",
        (email, "domain_auto_member", "email", email, now),
    )
    return True


def _sponsorship_eligibility_in_db(
    db: sqlite3.Connection, cfg: Config, subject: str, email: str, role: str | None
) -> int:
    if not sponsored_access_enabled() or role is None:
        return 0
    if not cfg.local:
        return 1
    # Administrator sponsorship follows the verified administrator role,
    # regardless of which grant or bootstrap identity conferred that role.
    if role == "admin":
        return 1
    if _mock_enabled(cfg) and subject.startswith("mock:"):
        return 1
    domain = email.rsplit("@", 1)[-1]
    grant = db.execute(
        "SELECT 1 FROM grants WHERE active=1 AND ((kind='email' AND value=?) OR (kind='domain' AND value=?)) LIMIT 1",
        (email, domain),
    ).fetchone()
    return int(grant is not None)


def _bootstrap_admin_email(db: sqlite3.Connection, cfg: Config) -> str | None:
    """Keep an established bootstrap identity independent from contact metadata."""
    bound = db.execute("SELECT email FROM bootstrap_subject").fetchall()
    if len(bound) == 1:
        return str(bound[0]["email"])
    if bound:
        return None
    return cfg.admin_contact_email


def _configured_bootstrap_admin_email(cfg: Config) -> str | None:
    with _db(cfg) as db:
        return _bootstrap_admin_email(db, cfg)


def sponsored_access_enabled() -> bool:
    """Allow the operator to disable hosted sponsorship without affecting local auth."""
    return os.environ.get("SIGMA_CLOUD_SPONSORED_ENABLED", "true").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def force_sponsored_mode_enabled() -> bool:
    """Opt in to server-enforced sponsorship for every otherwise eligible hosted user."""
    return os.environ.get("SIGMA_CLOUD_FORCE_SPONSORED_MODE", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def hosted_personal_enabled() -> bool:
    """The hosted Personal path must be a deliberate, fully configured opt-in."""
    cfg = config()
    return (
        cfg.enabled
        and not cfg.local
        and not cfg.error
        and os.environ.get("SIGMA_PERSONAL_HOSTED_ENABLED") == "1"
        and os.environ.get("SIGMA_PERSONAL_SHARED_MODE") == "1"
        and os.environ.get("SIGMA_PERSONAL_BROWSER_ENABLED") == "1"
        and bool(os.environ.get("SIGMA_PERSONAL_BROWSER_BROKER_SOCKET"))
        and bool(os.environ.get("SIGMA_PERSONAL_BROWSER_GATEWAY_ROOT"))
        and re.fullmatch(r"[0-9a-f]{64}", os.environ.get("SIGMA_AUTH_POC_RPC_SEED", "")) is not None
    )


def _persist_user_state(cfg: Config, principal: Principal) -> dict[str, Any]:
    """Return the persistent account model, refreshing revocable access fields."""
    workspace_id: str | None = None
    # All account-scoped SIGMA deployments, including real local Google
    # sign-ins, expose their per-user workspace in account status.
    from sigma.cloud_workspaces import (
        WorkspaceUnavailable,
        account_scoping_enabled,
        workspace_for_subject,
    )

    if account_scoping_enabled() and not (
        cfg.local and principal.subject.startswith("local-admin:")
    ):
        try:
            workspace_id = workspace_for_subject(principal.subject).workspace_id
        except WorkspaceUnavailable as exc:
            raise RuntimeError("Private workspace is unavailable.") from exc
    with _db(cfg) as db:
        first_member_session = (
            principal.role == "member"
            and db.execute(
                "SELECT 1 FROM user_state WHERE subject=?", (principal.subject,)
            ).fetchone()
            is None
        )
        sponsorship_eligible = _sponsorship_eligibility_in_db(
            db, cfg, principal.subject, principal.email, principal.role
        )
        # Eligible accounts start on sponsorship until they explicitly select
        # personal inference. The choice persists across status refreshes.
        model_access = "sponsored" if sponsorship_eligible else "personal"
        _upsert_user_state(
            db,
            principal.subject,
            principal.email,
            principal.role,
            workspace_id,
            sponsorship_eligible,
            model_access,
        )
        if sponsorship_eligible and (
            (cfg.local and os.environ.get("SIGMA_PERSONAL_BROWSER_LAB_ENABLED") == "1")
            or hosted_personal_enabled()
        ):
            # The local --prod worker can outlive a cancelled/failed sign-in.
            # An old Personal selection without a completed, subject-bound
            # authorization must never strand an eligible account at "Connect".
            # Preserve legitimate saved authorizations for worker restoration.
            stale_personal = db.execute(
                "SELECT 1 FROM user_state WHERE subject=? AND model_access='personal' "
                "AND NOT EXISTS(SELECT 1 FROM personal_authorizations "
                "WHERE subject=user_state.subject)",
                (principal.subject,),
            ).fetchone()
            if stale_personal:
                db.execute(
                    "UPDATE user_state SET model_access='sponsored',"
                    "model_access_selected=0,model_access_explicit=0,updated_at=? "
                    "WHERE subject=? AND model_access='personal'",
                    (_now(), principal.subject),
                )
        if first_member_session:
            # A local guest session can become a member when an administrator
            # adds the grant. That path has no new OAuth callback to set the
            # one-time welcome flag, so initialize it on first member access.
            db.execute(
                "UPDATE user_state SET invitation_welcome_pending=1 WHERE subject=? AND role='member'",
                (principal.subject,),
            )
        if not sponsored_access_enabled():
            outdated = db.execute(
                "SELECT 1 FROM user_state WHERE subject=? "
                "AND (model_access!='personal' OR sponsorship_eligible!=0)",
                (principal.subject,),
            ).fetchone()
            if outdated:
                db.execute(
                    "UPDATE user_state SET model_access='personal',sponsorship_eligible=0 "
                    "WHERE subject=?",
                    (principal.subject,),
                )
        row = db.execute(
            "SELECT email,role,access_active,workspace_id,sponsorship_eligible,model_access,model_access_selected,model_connection_status,invitation_welcome_pending FROM user_state WHERE subject=?",
            (principal.subject,),
        ).fetchone()
    assert row is not None
    return {
        "identity": {"email": row["email"], "verified": True},
        "access": {"status": "invited" if row["access_active"] else "revoked", "role": row["role"]},
        "workspace": {"available": bool(row["workspace_id"]), "id": row["workspace_id"]},
        "model_access": {"mode": row["model_access"], "connection": row["model_connection_status"]},
        "sponsorship": {
            "eligible": bool(row["sponsorship_eligible"]),
            "forced": bool(
                (
                    (not cfg.local and force_sponsored_mode_enabled())
                    or (cfg.local and _local_sponsored_test_mode(cfg))
                )
                and row["sponsorship_eligible"]
            ),
        },
        "invitation_welcome_pending": (
            bool(row["invitation_welcome_pending"]) and row["role"] != "admin"
        ),
    }


def _upsert_user_state(
    db: sqlite3.Connection,
    subject: str,
    email: str,
    role: str,
    workspace_id: str | None,
    sponsorship_eligible: int,
    model_access: str,
) -> None:
    current = db.execute(
        "SELECT email,role,access_active,workspace_id,sponsorship_eligible,"
        "model_access,model_access_selected FROM user_state WHERE subject=?",
        (subject,),
    ).fetchone()
    if current is not None:
        selected = current["model_access_selected"] if sponsorship_eligible else 0
        effective_mode = (
            "personal"
            if not sponsorship_eligible
            else model_access
            if not selected
            else current["model_access"]
        )
        if (
            current["email"] == email
            and current["role"] == role
            and bool(current["access_active"])
            and current["workspace_id"] == workspace_id
            and current["sponsorship_eligible"] == sponsorship_eligible
            and current["model_access"] == effective_mode
            and current["model_access_selected"] == selected
        ):
            return  # Account-status reads must not acquire a SQLite writer lock.
    db.execute(
        """INSERT INTO user_state(subject,email,role,access_active,workspace_id,
               sponsorship_eligible,model_access,model_access_selected,model_connection_status,updated_at)
           VALUES(?,?,?,1,?,?,?,0,'checking',?)
           ON CONFLICT(subject) DO UPDATE SET email=excluded.email,
               role=excluded.role,access_active=1,workspace_id=excluded.workspace_id,
               sponsorship_eligible=excluded.sponsorship_eligible,
               model_access=CASE WHEN excluded.sponsorship_eligible=0 THEN 'personal'
                   WHEN user_state.model_access_selected=0 THEN excluded.model_access
                   ELSE user_state.model_access END,
               model_access_selected=CASE WHEN excluded.sponsorship_eligible=0 THEN 0
                   ELSE user_state.model_access_selected END,
               updated_at=excluded.updated_at""",
        (subject, email, role, workspace_id, sponsorship_eligible, model_access, _now()),
    )


def model_access_for_subject(subject: str) -> str:
    cfg = config()
    if not cfg.enabled or cfg.error:
        raise RuntimeError("Account connection choice is unavailable.")
    with _db(cfg) as db:
        row = db.execute(
            "SELECT model_access,sponsorship_eligible FROM user_state WHERE subject=? AND access_active=1",
            (subject,),
        ).fetchone()
    if row is None:
        raise RuntimeError("Authorized account state is unavailable.")
    if not sponsored_access_enabled():
        return "personal"
    if (
        (not cfg.local and force_sponsored_mode_enabled())
        or (cfg.local and _local_sponsored_test_mode(cfg))
    ) and row["sponsorship_eligible"]:
        return "sponsored"
    return str(row["model_access"])


def set_model_access(subject: str, mode: str) -> None:
    if mode not in {"personal", "sponsored"}:
        raise ValueError("Unsupported model connection choice.")
    if mode == "sponsored" and not sponsored_access_enabled():
        raise PermissionError("Sponsored access is disabled.")
    cfg = config()
    if not cfg.enabled or cfg.error:
        raise RuntimeError("Hosted connection choice is unavailable.")
    with _db(cfg) as db:
        eligibility = db.execute(
            "SELECT sponsorship_eligible,"
            "EXISTS(SELECT 1 FROM personal_authorizations WHERE subject=user_state.subject) "
            "AS personal_authorized FROM user_state WHERE subject=? AND access_active=1",
            (subject,),
        ).fetchone()
        if (
            mode == "personal"
            and (
                (not cfg.local and force_sponsored_mode_enabled())
                or _local_sponsored_test_mode(cfg)
            )
            and sponsored_access_enabled()
            and eligibility is not None
            and eligibility["sponsorship_eligible"]
        ):
            raise PermissionError("Sponsored mode is required for this account.")
        if (
            mode == "personal"
            and eligibility is not None
            and eligibility["sponsorship_eligible"]
            and not eligibility["personal_authorized"]
        ):
            # A mode flag is not evidence of OAuth. This subject-bound record
            # is written only after a successful local OAuth callback with plan
            # scopes, and survives later token/provider failures.
            raise PermissionError(
                "Connect your personal ChatGPT account before selecting personal access."
            )
        changed = db.execute(
            "UPDATE user_state SET model_access=?,model_access_selected=1,model_access_explicit=1,updated_at=? WHERE subject=? AND access_active=1"
            + (" AND sponsorship_eligible=1" if mode == "sponsored" else ""),
            (mode, _now(), subject),
        ).rowcount
        if changed != 1:
            raise PermissionError("This account is not eligible for the selected connection.")


def record_personal_authorization(subject: str) -> None:
    """Record successful plan-permitted OAuth for an eligible local subject."""
    cfg = config()
    if not cfg.enabled or cfg.error or (not cfg.local and not hosted_personal_enabled()):
        raise RuntimeError("Personal ChatGPT authorization is unavailable.")
    with _db(cfg) as db:
        row = db.execute(
            "SELECT access_active,sponsorship_eligible FROM user_state WHERE subject=?",
            (subject,),
        ).fetchone()
        if row is None or not row["access_active"]:
            raise RuntimeError("Authorized account state is unavailable.")
        if row["sponsorship_eligible"]:
            db.execute(
                "INSERT INTO personal_authorizations(subject,authorized_at) VALUES(?,?) "
                "ON CONFLICT(subject) DO UPDATE SET authorized_at=excluded.authorized_at",
                (subject, _now()),
            )


def clear_personal_authorization(subject: str) -> None:
    """Forget local Personal authorization and return eligible users to Sponsored."""
    cfg = config()
    if not cfg.enabled or cfg.error or (not cfg.local and not hosted_personal_enabled()):
        raise RuntimeError("Personal ChatGPT is unavailable.")
    sponsored_enabled = sponsored_access_enabled()
    with _db(cfg) as db:
        changed = db.execute(
            "UPDATE user_state SET model_access=CASE WHEN sponsorship_eligible=1 AND ? "
            "THEN 'sponsored' ELSE 'personal' END, model_access_selected=1, "
            "model_access_explicit=1, updated_at=? WHERE subject=? AND access_active=1",
            (sponsored_enabled, _now(), subject),
        ).rowcount
        if changed != 1:
            raise PermissionError("Authorized account state is unavailable.")
        db.execute("DELETE FROM personal_authorizations WHERE subject=?", (subject,))


def persist_model_connection_status(subject: str, status: str) -> None:
    """Persist provider connectivity from a server-side check for this identity."""
    allowed = {
        "checking",
        "connected",
        "unconfigured",
        "disconnected",
        "unauthorized",
        "forbidden",
        "limited",
        "unavailable",
        "invalid_response",
        "reauth_required",
    }
    cfg = config()
    if not cfg.enabled or cfg.error or status not in allowed:
        raise RuntimeError("Model connection state is unavailable.")
    with _db(cfg) as db:
        changed = db.execute(
            "UPDATE user_state SET model_connection_status=?,updated_at=? WHERE subject=? AND access_active=1",
            (status, _now(), subject),
        ).rowcount
        if changed != 1:
            raise RuntimeError("Authorized account state is unavailable.")


def _sync_user_state_in_db(db: sqlite3.Connection, cfg: Config) -> None:
    """Persist current revocable roles/eligibility without touching usage history."""
    for row in db.execute("SELECT subject,email,role FROM user_state").fetchall():
        role = _authorization_in_db(db, cfg, row["subject"], row["email"])
        db.execute(
            "UPDATE user_state SET role=?,access_active=?,sponsorship_eligible=?,model_access=CASE WHEN ? THEN model_access ELSE 'personal' END,updated_at=? WHERE subject=?",
            (
                role or row["role"],
                int(role is not None),
                _sponsorship_eligibility_in_db(db, cfg, row["subject"], row["email"], role),
                int(sponsored_access_enabled()),
                _now(),
                row["subject"],
            ),
        )


def resolve_session(raw: str | None) -> Principal | None:
    return _resolve_session(raw)


def revalidate_admitted_session(raw: str | None) -> Principal | None:
    """Internal live-connection check; no new request may bypass proof verification."""
    return _resolve_session(raw, verify_proof=False)


def _session_role_in_db(
    db: sqlite3.Connection, cfg: Config, subject: str, email: str
) -> str | None:
    role = _authorization_in_db(db, cfg, subject, email)
    protected = email in {_bootstrap_admin_email(db, cfg), cfg.admin_contact_email}
    if role == "member" or (role is None and not protected):
        _materialize_domain_member(db, subject, email)
        role = _authorization_in_db(db, cfg, subject, email)
    if role is None and cfg.local and not protected:
        from sigma import project_collaboration

        if project_collaboration.has_invited_collaborator(email):
            role = "member"
    return role


def _admitted_selector(raw: str | None, principal: Principal | None) -> tuple[str, str] | None:
    if raw is None or principal is None:
        return None
    return login_sessions.selector_hash(raw), principal.subject


def _resolve_session(raw: str | None, *, verify_proof: bool = True) -> Principal | None:
    cfg = config()
    if (
        cfg.enabled
        and cfg.local
        and not cfg.error
        and not _mock_enabled(cfg)
        and os.environ.get("SIGMA_LOCAL_AUTO_ADMIN") == "true"
        and cfg.admin_contact_email
        # A configured Google sign-in makes this a multi-user server:
        # never give an unauthenticated browser the local administrator.
        and not cfg.client_id
        and not cfg.client_secret
        and not raw
    ):
        return Principal("local-admin:" + cfg.admin_contact_email, cfg.admin_contact_email, "admin")
    if not cfg.enabled or cfg.error or not raw or len(raw) > 128:
        return None
    with _db(cfg) as db:
        row = login_sessions.lookup(db, raw, _now(), verify_proof=verify_proof)
        if row is None:
            return None
        role = _session_role_in_db(db, cfg, row["subject"], row["email"])
        # A verified Google identity remains signed in locally while awaiting
        # an invitation. This is identity only: middleware keeps guest access
        # on the public sample and invitation paths below.
        if not role and cfg.local and row["created_at"] is None:
            return Principal(row["subject"], row["email"], "guest")
        if not role:
            db.execute("DELETE FROM sessions WHERE token_hash=?", (row["token_hash"],))
            db.execute(
                "UPDATE user_state SET access_active=0,sponsorship_eligible=0,updated_at=? WHERE subject=?",
                (_now(), row["subject"]),
            )
            return None
        eligible = _sponsorship_eligibility_in_db(db, cfg, row["subject"], row["email"], role)
        sponsored_enabled = sponsored_access_enabled()
        saved = db.execute(
            "SELECT role,access_active,sponsorship_eligible,model_access "
            "FROM user_state WHERE subject=?",
            (row["subject"],),
        ).fetchone()
        # Session validation is a read unless role/allowance/model access changed.
        model_access = (
            saved["model_access"] if saved is not None and sponsored_enabled else "personal"
        )
        if saved is not None and (
            saved["role"] != role
            or not saved["access_active"]
            or saved["sponsorship_eligible"] != eligible
            or saved["model_access"] != model_access
        ):
            db.execute(
                "UPDATE user_state SET role=?,access_active=1,sponsorship_eligible=?,"
                "model_access=?,updated_at=? WHERE subject=?",
                (role, eligible, model_access, _now(), row["subject"]),
            )
        return Principal(row["subject"], row["email"], role)


_GUEST_PROJECT_READ_PATHS = {
    "/api/projects/inspect",
    "/api/projects/strategies",
    "/api/projects/events",
    "/api/projects/research-limits",
    "/api/projects/current-understanding",
    "/api/projects/persistent-research-knowledge",
    "/api/projects/research-sessions",
    "/api/projects/research-executions",
    "/api/projects/papers",
    "/api/projects/papers/preflight",
    "/api/projects/papers/progress",
    "/api/projects/proposals/config",
    "/api/projects/text",
    "/api/projects/recent",
    "/api/projects/research-qa",
    "/api/projects/evidence",
    "/api/projects/audit",
    "/api/projects/export",
    "/api/projects/download",
    "/api/projects/export/report",
    "/api/projects/destination",
}


def public_sample_paper_path(method: str, path: str) -> bool:
    """Only the immutable sample PDF viewer is public, never arbitrary project papers."""
    return (
        method == "GET"
        and re.fullmatch(
            r"/api/projects/samples/[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?/top-paper/pdf",
            path,
        )
        is not None
    )


# These operations are intentionally manual and confined to the server-owned
# ephemeral guest workspace. This is NOT a general guest write permission.
_GUEST_MANUAL_PROJECT_WRITES = {
    ("POST", "/api/projects/create"),
    ("POST", "/api/projects/update"),
    ("POST", "/api/projects/save-as"),
    ("POST", "/api/projects/strategies"),
    ("POST", "/api/projects/strategies/edit"),
    ("POST", "/api/projects/strategies/remove"),
    ("POST", "/api/projects/strategies/enabled"),
    ("POST", "/api/projects/strategies/stage"),
    ("POST", "/api/projects/strategies/reorder"),
    ("POST", "/api/projects/text/source"),
    ("POST", "/api/projects/recent/forget"),
    ("DELETE", "/api/projects"),
}


def _guest_project_route_allowed(method: str, path: str) -> bool:
    """Allow safe manual exploration; model and collaboration actions stay denied."""
    if (method, path) in _GUEST_MANUAL_PROJECT_WRITES:
        return True
    if method == "GET" and re.fullmatch(
        r"/api/projects/research-qa/[0-9a-f]{32}(?:/browser|/markdown)?", path
    ):
        return True
    if method == "GET" and re.fullmatch(r"/api/projects/evidence/[0-9a-f]{32}/pdf", path):
        return True
    if method == "GET" and (path == "/api/projects/samples" or path in _GUEST_PROJECT_READ_PATHS):
        return True
    if method == "POST" and path in {
        "/api/projects/samples/open",
        "/api/projects/open",
        "/api/projects/close",
    }:
        return True
    if method != "GET":
        return False
    parts = path.split("/")
    if len(parts) == 5 and parts[:3] == ["", "api", "projects"]:
        resource, identifier = parts[3:]
        if resource == "research-sessions" and identifier:
            return True
        if (
            resource == "papers"
            and identifier
            and identifier not in {"preflight", "unfinished-checkpoints"}
        ):
            return True
        if resource == "research-executions" and identifier:
            return True
    if (
        len(parts) == 7
        and parts[:3] == ["", "api", "projects"]
        and parts[3] == "research-executions"
        and parts[4]
        and parts[5] == "artifacts"
        and parts[6]
    ):
        return True
    # The five-segment Paper read is handled above, with restricted
    # internal checkpoint routes explicitly excluded.
    return bool(
        len(parts) == 6
        and parts[:3] == ["", "api", "projects"]
        and parts[3] == "papers"
        and parts[4]
        and parts[5] in {"pdf", "txt", "tex"}
    )


async def _guest_project_response(request: Request, call_next, principal: Principal | None = None):
    """Run one allowlisted operation within a temporary guest-only workspace."""
    from sigma import cloud_workspaces

    cfg = config()
    subject = principal.subject if principal is not None else None
    token = request.cookies.get(_cookie_name(GUEST_COOKIE, cfg))
    workspace = cloud_workspaces.guest_workspace(token, subject=subject) if token else None
    if workspace is None:
        token = secrets.token_hex(32)
        workspace = cloud_workspaces.guest_workspace(token, create=True, subject=subject)
    if workspace is None:
        return _guest_secure_response(
            JSONResponse({"error": "Guest workspace is unavailable."}, status_code=503)
        )
    request.state.cloud_guest_workspace = workspace
    # Mark authenticated and anonymous guests so project reads can suppress
    # provider discovery and queued session dispatch.
    guest_principal = principal or Principal("guest-workspace", "guest@localhost.invalid", "guest")
    request.state.cloud_principal = guest_principal
    principal_token = _CURRENT_PRINCIPAL.set(guest_principal)
    try:
        response = await call_next(request)
    finally:
        _CURRENT_PRINCIPAL.reset(principal_token)
    response.set_cookie(
        _cookie_name(GUEST_COOKIE, cfg),
        token,
        **_cookie_options(cfg, GUEST_COOKIE, max_age=SESSION_SECONDS),
    )
    return _guest_secure_response(response)


def _guest_secure_response(response: Response) -> Response:
    """Keep guest-scoped project content out of shared caches and embedders."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    return response


# Explicit successful human actions, not periodic presence/diagnostic POSTs,
# read-only previews, initial page hydration, or token refresh.
_ACTIVITY_PATH = re.compile(
    r"^/api/(?:user-preferences/[\w-]+(?:/recover)?|project-types(?:/[^/]+)?|"
    r"projects/(?:create|init|update|description|import|save-as|pin|guest-copy|"
    r"recent/(?:pin|forget)|strategies(?:/[\w-]+)?|strategy-suggestions|"
    r"strategy-inference|research-limits|research-qa(?:/[^/]+)?|"
    r"research-sessions/(?:start|mock|[^/]+(?:/(?:settings|control|interventions"
    r"(?:/[^/]+/withdraw)?))?)|research-executions|"
    r"papers(?:/(?:cancel|discard|restart|[^/]+(?:/(?:rewind|score|eli5))?))?|"
    r"evidence(?:/(?:link|[^/]+(?:/(?:enabled|link))?))?|"
    r"proposals(?:/(?:cancel|agentic))?|collaboration(?:/leave)?)|"
    r"projects|chat/(?:message|turn|supervisor)|"
    r"cloud-auth/admin/grants(?:/.*)?)$"
)


def meaningful_request(method: str, path: str) -> bool:
    return (
        method in {"POST", "PUT", "PATCH", "DELETE"}
        and bool(_ACTIVITY_PATH.fullmatch(path))
        and path
        not in {
            "/api/projects/papers/unfinished-checkpoints",
            "/api/projects/evidence/link/alternatives",
        }
    )


def account_role(principal: Principal) -> str | None:
    """Revalidate account grants independently of the browser login lifetime."""
    cfg = config()
    if not cfg.enabled or cfg.error:
        return None
    if cfg.local and principal.subject.startswith("local-admin:"):
        return "admin" if resolve_session(None) == principal else None
    with _db(cfg) as db:
        return _session_role_in_db(db, cfg, principal.subject, principal.email)


def record_login_activity(
    principal: Principal, admission: tuple[str, str] | None = None, path: str | None = None
) -> None:
    """Only a verified account and current authorization may extend idle time."""
    if principal.role not in {"member", "admin"}:
        return
    cfg = config()
    if not cfg.enabled or cfg.error:
        return
    try:
        if path is not None:
            from sigma.projects import project_path

            project_path(path)
        with _db(cfg) as db:
            db.execute("BEGIN IMMEDIATE")
            now = _now()
            row = None
            if admission is not None:
                row = db.execute(
                    "SELECT * FROM sessions WHERE token_hash=? AND subject=?", admission
                ).fetchone()
                if row is None or row["subject"] != principal.subject:
                    return
                if login_sessions.expiry(db, row) <= now:
                    return
            role = _session_role_in_db(db, cfg, principal.subject, principal.email)
            if role not in {"member", "admin"}:
                return
            if row is not None:
                login_sessions.activate_legacy_member(db, row, now)
            login_sessions.touch_subject(db, principal.subject, now)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        # An advisory idle-clock update must not invalidate paid work/results.
        logging.getLogger("sigma.auth").warning(
            "login.activity_update_unavailable error_type=%s", type(exc).__name__
        )


async def middleware(request: Request, call_next):
    cfg = config()
    if not cfg.enabled:
        return await call_next(request)
    path = request.url.path
    if public_sample_paper_path(request.method, path):
        return await call_next(request)
    public = (
        path == "/api/ui-instance"
        or (cfg.local and path == "/api/local-runtime/build" and request.method == "GET")
        or path
        in {
            "/api/cloud-auth/status",
            "/api/cloud-auth/login",
            "/api/cloud-auth/callback",
            "/api/cloud-auth/mail/cli-bridge-ready",
            "/api/cloud-auth/denied",
        }
    )
    public = public or (request.method == "GET" and path.startswith("/api/ai/auth/callback/"))
    public = public or (path == "/api/cloud-auth/mock/select" and _mock_enabled(cfg))
    public = public or (path == "/api/cloud-auth/window/adopt" and request.method == "POST")
    public = public or (path == "/api/cloud-auth/invitation-request" and request.method == "POST")
    public = public or (path == "/api/cloud-auth/feedback" and request.method == "POST")
    demo_public = path in {"/api/cloud-demo/", "/api/cloud-demo/report"} and request.method in {
        "GET",
        "HEAD",
    }
    if cfg.error:
        guest_catalog = path == "/api/projects/samples" and request.method == "GET"
        guest_open = path == "/api/projects/samples/open" and request.method == "POST"
        guest_types = path == "/api/project-types" and request.method == "GET"
        if guest_catalog or guest_open or guest_types:
            origin = request.headers.get("origin")
            allowed = {cfg.origin, "http://127.0.0.1:5173", "http://localhost:5173"}
            if guest_open and origin not in allowed:
                return JSONResponse({"error": "Request origin is not authorized."}, status_code=403)
            from sigma import cloud_workspaces

            guest_cookie = _cookie_name(GUEST_COOKIE, cfg)
            guest_token = request.cookies.get(guest_cookie)
            workspace = cloud_workspaces.guest_workspace(guest_token) if guest_token else None
            if workspace is None:
                guest_token = secrets.token_hex(32)
                workspace = cloud_workspaces.guest_workspace(guest_token, create=True)
            assert workspace is not None and guest_token is not None
            request.state.cloud_guest_workspace = workspace
            response = await call_next(request)
            response.set_cookie(
                guest_cookie,
                guest_token,
                **_cookie_options(cfg, guest_cookie, max_age=SESSION_SECONDS),
            )
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
            return response
        if public:
            return await call_next(request)
        return JSONResponse({"error": "Cloud authentication is not ready."}, status_code=503)
    origin = request.headers.get("origin")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and origin != cfg.origin:
        return JSONResponse({"error": "Request origin is not authorized."}, status_code=403)
    if public or demo_public:
        return await call_next(request)
    raw = _raw_session(request, cfg)
    try:
        principal = await run_in_threadpool(resolve_session, raw)
    except (sqlite3.Error, OSError, RuntimeError):
        return JSONResponse(
            {"error": "Cloud authentication is temporarily unavailable."}, status_code=503
        )
    if principal is None:
        if path == "/api/project-types" and request.method == "GET":
            return await call_next(request)
        guest_cookie = _cookie_name(GUEST_COOKIE, cfg)
        guest_token = request.cookies.get(guest_cookie)
        guest_workspace = None
        if guest_token:
            from sigma import cloud_workspaces

            guest_workspace = cloud_workspaces.guest_workspace(guest_token)
        create_guest = (
            (path == "/api/projects/samples" and request.method == "GET")
            or (path == "/api/projects/samples/open" and request.method == "POST")
            or (path == "/api/projects/create" and request.method == "POST")
            # My Work may be the first request after a member signs out or a
            # visitor restores that tab. Establish a private empty workspace
            # rather than returning a member-only 401.
            or (path == "/api/projects/recent" and request.method == "GET")
        )
        if (path == "/api/projects" or path.startswith("/api/projects/")) and (
            guest_workspace is not None or create_guest
        ):
            if not _guest_project_route_allowed(request.method, path):
                return _guest_secure_response(
                    JSONResponse(
                        {"error": "This project operation requires member access."},
                        status_code=403,
                    )
                )
            return await _guest_project_response(request, call_next)
        # An unauthorized request can have been dispatched before a different
        # window completes sign-in. Its delayed response must not erase that
        # newer HttpOnly default or any scoped session. Invalid tokens still
        # fail closed; explicit login/logout owns cookie mutation.
        return JSONResponse({"error": "Authentication required."}, status_code=401)
    if principal.role == "guest":
        guest_auth_paths = {
            ("POST", "/api/cloud-auth/logout"),
            ("POST", "/api/cloud-auth/invitation-request"),
            ("POST", "/api/cloud-auth/feedback"),
        }
        if path == "/api/project-types" and request.method == "GET":
            return await call_next(request)
        if path == "/api/projects" or path.startswith("/api/projects/"):
            if not _guest_project_route_allowed(request.method, path):
                return _guest_secure_response(
                    JSONResponse(
                        {"error": "This project operation requires member access."},
                        status_code=403,
                    )
                )
            return await _guest_project_response(request, call_next, principal)
        if path != "/api/cloud-auth/status" and (request.method, path) not in guest_auth_paths:
            return JSONResponse({"error": "Member access requires an invitation."}, status_code=403)
    if path.startswith("/api/cloud-auth/admin/") and principal.role != "admin":
        return JSONResponse({"error": "Administrator access required."}, status_code=403)
    if (
        path.startswith("/api/cloud-auth/admin/grants")
        and request.method in {"POST", "PUT", "DELETE"}
        and not principal.subject.startswith("local-admin:")
    ):
        raw = _raw_session(request, cfg)
        with _db(cfg) as db:
            fresh = bool(raw and login_sessions.is_fresh(db, raw, _now()))
        if not fresh:
            return JSONResponse(
                {"error": "Sign in again with Google before changing access or spending grants."},
                status_code=403,
            )
    # Only the explicitly configured shared worker may serve a hosted Personal
    # browser. The legacy OAuth routes never become hosted user endpoints.
    hosted_personal_route = hosted_personal_enabled() and (
        (
            request.method == "GET"
            and path
            in {
                "/api/ai/personal-browser/status",
                "/api/ai/personal-browser/account",
                "/api/ai/personal-browser/preview-state",
                "/api/ai/personal-browser/test-account",
                "/api/ai/personal-browser/view",
            }
        )
        or (request.method == "GET" and path.startswith("/api/ai/personal-browser/window/"))
        or (
            request.method == "POST"
            and path
            in {
                "/api/ai/personal-browser/start",
                "/api/ai/personal-browser/stop",
                "/api/ai/personal-browser/disconnect",
            }
        )
    )
    if (
        path.startswith("/api/ai/")
        and not cfg.local
        and not (
            hosted_personal_route
            or (request.method == "GET" and path == "/api/ai/gemini/connections")
            or (
                request.method == "GET"
                and re.fullmatch(
                    r"/api/ai/gemini/operations/[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}"
                    r"-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
                    path,
                )
            )
            or (
                request.method == "POST"
                and path
                in {
                    "/api/ai/gemini/start",
                    "/api/ai/gemini/status",
                    "/api/ai/gemini/projects",
                    "/api/ai/gemini/confirm",
                    "/api/ai/gemini/cancel",
                    "/api/ai/gemini/disconnect",
                }
            )
            or (request.method == "GET" and path in {"/api/ai/models", "/api/ai/connection"})
            or (request.method == "POST" and path == "/api/ai/mode")
            or (
                principal.role == "admin"
                and request.method == "POST"
                and path == "/api/ai/sponsor-auth/begin"
            )
            or (
                principal.role == "admin"
                and request.method == "GET"
                and path.startswith(("/api/ai/auth/open/", "/api/ai/auth/attempt/"))
            )
            or (
                principal.role == "admin"
                and request.method == "POST"
                and path.startswith("/api/ai/auth/cancel/")
            )
        )
    ):
        return JSONResponse(
            {"error": "AI provider authorization is unavailable in cloud mode."}, status_code=403
        )
    if _mock_enabled(cfg) and principal.subject.startswith("mock:"):
        # Keep normal project CRUD available for UI acceptance testing.
        # The allowlisted mock research route is deterministic and provider-free.
        # Keep live AI/provider and other research execution routes server-denied.
        # Explicitly allow known provider-free project mutations. New routes
        # fail closed until reviewed, instead of relying on name heuristics.
        safe_project_writes = {
            "/api/projects/open",
            "/api/projects/init",
            "/api/projects/close",
            "/api/projects/create",
            "/api/projects/update",
            "/api/projects/description",  # Authored text only; no AI/provider calls.
            "/api/projects/research-limits",
            "/api/projects/strategies",
            "/api/projects/strategies/remove",
            "/api/projects/strategies/edit",
            "/api/projects/strategies/enabled",
            "/api/projects/strategies/stage",
            "/api/projects/strategies/reorder",
            "/api/projects/text/source",
            "/api/projects/recent/forget",
            "/api/projects/collaboration/leave",
            "/api/projects/samples/open",
            "/api/projects/research-sessions/mock",
            "/api/projects/papers/discard",  # Provider-free removal; ACL and run fencing apply.
            "/api/projects/guest-copy",
        }
        project_write = (
            path == "/api/projects" or path.startswith("/api/projects/")
        ) and request.method not in {
            "GET",
            "HEAD",
            "OPTIONS",
        }
        mock_session_control = (
            request.method == "POST"
            and re.fullmatch(r"/api/projects/research-sessions/[^/]+/control", path) is not None
        )
        # Stop only cancels an existing authorized task. It cannot admit
        # generation or contact a provider, including in mock-auth fixtures.
        mock_paper_stop = request.method == "POST" and path == "/api/projects/papers/cancel"
        # Source Material edits are deterministic project CRUD, not paid
        # inference. Permit only the reviewed routes/methods in mock-auth
        # browser acceptance; all provider and execution endpoints stay denied.
        evidence_id_path = re.fullmatch(r"/api/projects/evidence/[0-9a-f]{32}", path) is not None
        evidence_link_path = (
            re.fullmatch(r"/api/projects/evidence/[0-9a-f]{32}/link", path) is not None
        )
        evidence_enabled_path = (
            re.fullmatch(r"/api/projects/evidence/[0-9a-f]{32}/enabled", path) is not None
        )
        safe_evidence_mutation = False
        if request.method == "POST":
            safe_evidence_mutation = path in {
                "/api/projects/evidence",
                "/api/projects/evidence/link",
            }
        elif request.method == "PUT":
            safe_evidence_mutation = evidence_link_path
        elif request.method == "PATCH":
            safe_evidence_mutation = evidence_enabled_path
        elif request.method == "DELETE":
            safe_evidence_mutation = evidence_id_path
        if path.startswith(("/api/ai/", "/api/chat/", "/api/cloud-research/")) or (
            project_write
            and path not in safe_project_writes
            and not mock_session_control
            and not mock_paper_stop
            and not safe_evidence_mutation
        ):
            scenario = _mock_allowance(cfg, principal.subject)
            mode = model_access_for_subject(principal.subject)
            message = (
                "Simulated sponsorship allowance exhausted."
                if mode == "sponsored" and scenario["scenario"] == "exhausted"
                else "Mock walkthrough: research execution is disabled to prevent real provider charges."
            )
            return JSONResponse({"error": message, "simulated": True}, status_code=403)
    request.state.cloud_principal = principal
    admission = _admitted_selector(raw, principal)
    request.state.login_admission = admission
    principal_token = _CURRENT_PRINCIPAL.set(principal)
    try:
        response = await call_next(request)
        if (
            admission is not None
            and principal.role in {"member", "admin"}
            and 200 <= response.status_code < 300
            and meaningful_request(request.method, path)
        ):
            await run_in_threadpool(record_login_activity, principal, admission)
    finally:
        _CURRENT_PRINCIPAL.reset(principal_token)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"
    # The authenticated Personal browser is a same-origin iframe of
    # SIGMA's own noVNC viewer, not an iframe of OpenAI. Its route provides a
    # restrictive nonce-based CSP with frame-ancestors 'self'. Preserve that
    # policy; the global anti-framing override otherwise silently prevents the
    # viewer script and WebSocket from ever starting despite HTTP 200 on /view.
    # All other responses, including failed/hosted viewer requests, fail closed.
    viewer_csp = response.headers.get("Content-Security-Policy", "")
    allow_local_viewer = (
        (cfg.local or hosted_personal_enabled())
        and request.method == "GET"
        and path == "/api/ai/personal-browser/view"
        and response.status_code == 200
        and viewer_csp.startswith("default-src 'none'; ")
        and "frame-ancestors 'self'" in viewer_csp
    )
    if not allow_local_viewer:
        response.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    return response


# Mock identities are available only on the loopback-only local auth server.
_MOCK_IDENTITIES = {
    "member-a": ("mock-member-a@localhost.invalid", "member"),
    "member-b": ("mock-member-b@localhost.invalid", "member"),
    "admin": ("mock-admin@localhost.invalid", "admin"),
    "uninvited": ("mock-uninvited@localhost.invalid", None),
}


def _mock_enabled(cfg: Config) -> bool:
    try:
        origin = urlsplit(cfg.origin or "")
        local_origin = (
            origin.scheme == "http"
            and origin.hostname in {"127.0.0.1", "localhost", "::1"}
            and origin.port is not None
            and not origin.username
            and not origin.password
            and not origin.path
            and not origin.query
            and not origin.fragment
        )
    except ValueError:
        local_origin = False
    return (
        cfg.enabled
        and cfg.local
        and not cfg.error
        and os.environ.get("SIGMA_MOCK_AUTH", "").strip() == "1"
        and local_origin
        and os.environ.get("SIGMA_CLOUD_AUTH_LOCAL", "").strip().lower() in {"1", "true", "yes"}
    )


def _local_sponsored_test_mode(cfg: Config) -> bool:
    """Force sponsored UI state only in an explicitly enabled loopback launch."""
    try:
        origin = urlsplit(cfg.origin or "")
        loopback = (
            origin.scheme == "http"
            and origin.hostname in {"127.0.0.1", "localhost", "::1"}
            and origin.port is not None
            and not origin.username
            and not origin.password
            and not origin.path
            and not origin.query
            and not origin.fragment
        )
    except ValueError:
        loopback = False
    return (
        cfg.enabled
        and cfg.local
        and not cfg.error
        and loopback
        and os.environ.get("SIGMA_LOCAL_SPONSORED_TEST_MODE", "").strip().lower()
        in {"1", "true", "yes"}
    )


_MOCK_ALLOWANCES = {"available": 25.0, "low": 1.0, "exhausted": 0.0}


def _mock_allowance(cfg: Config, subject: str) -> dict[str, Any]:
    with _db(cfg) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS mock_allowances (
                subject TEXT PRIMARY KEY, scenario TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )"""
        )
        row = db.execute(
            "SELECT scenario FROM mock_allowances WHERE subject=?", (subject,)
        ).fetchone()
    scenario = row["scenario"] if row else "available"
    return {"scenario": scenario, "remaining_usd": _MOCK_ALLOWANCES[scenario], "simulated": True}


@router.get("/mock/funding")
def mock_funding(request: Request):
    cfg = config()
    if not _mock_enabled(cfg):
        raise HTTPException(404, "Not found")
    principal = resolve_session(_raw_session(request, cfg))
    if principal is None or not principal.subject.startswith("mock:"):
        raise HTTPException(401, "Choose a mock member first.")
    _persist_user_state(cfg, principal)
    return {
        "mode": model_access_for_subject(principal.subject),
        "allowance": _mock_allowance(cfg, principal.subject),
        "provider": _mock_provider(cfg, principal.subject),
    }


@router.post("/mock/allowance")
def mock_allowance(request: Request, scenario: str):
    cfg = config()
    if not _mock_enabled(cfg):
        raise HTTPException(404, "Not found")
    if request.headers.get("origin") != cfg.origin:
        raise HTTPException(403, "Request origin is not authorized.")
    if request.client is None or request.client.host not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(403, "Mock authentication requires a loopback client.")
    principal = resolve_session(_raw_session(request, cfg))
    if principal is None or not principal.subject.startswith("mock:"):
        raise HTTPException(401, "Choose a mock member first.")
    if scenario not in _MOCK_ALLOWANCES:
        raise HTTPException(400, "Unknown mock allowance scenario.")
    with _db(cfg) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS mock_allowances (
                subject TEXT PRIMARY KEY, scenario TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            )"""
        )
        db.execute(
            """INSERT INTO mock_allowances(subject,scenario,updated_at) VALUES(?,?,?)
            ON CONFLICT(subject) DO UPDATE SET scenario=excluded.scenario,
            updated_at=excluded.updated_at""",
            (principal.subject, scenario, _now()),
        )
    return _mock_allowance(cfg, principal.subject)


_MOCK_PROVIDERS = {"connected", "unavailable", "error"}


def _mock_provider(cfg: Config, subject: str) -> str:
    with _db(cfg) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS mock_providers (
            subject TEXT PRIMARY KEY, scenario TEXT NOT NULL, updated_at INTEGER NOT NULL
        )""")
        row = db.execute(
            "SELECT scenario FROM mock_providers WHERE subject=?", (subject,)
        ).fetchone()
    return str(row["scenario"]) if row else "connected"


@router.post("/mock/provider")
def mock_provider(request: Request, scenario: str):
    cfg = config()
    if not _mock_enabled(cfg):
        raise HTTPException(404, "Not found")
    if (
        request.headers.get("origin") != cfg.origin
        or request.client is None
        or request.client.host not in {"127.0.0.1", "::1", "localhost"}
    ):
        raise HTTPException(403, "Mock scenario changes require a same-origin loopback client.")
    principal = resolve_session(_raw_session(request, cfg))
    if principal is None or not principal.subject.startswith("mock:"):
        raise HTTPException(401, "Choose a mock member first.")
    if scenario not in _MOCK_PROVIDERS:
        raise HTTPException(400, "Unknown mock provider scenario.")
    with _db(cfg) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS mock_providers (
            subject TEXT PRIMARY KEY, scenario TEXT NOT NULL, updated_at INTEGER NOT NULL
        )""")
        db.execute(
            """INSERT INTO mock_providers(subject,scenario,updated_at) VALUES(?,?,?)
            ON CONFLICT(subject) DO UPDATE SET scenario=excluded.scenario,updated_at=excluded.updated_at""",
            (principal.subject, scenario, _now()),
        )
    return {"provider": scenario, "simulated": True}


@router.post("/mock/model-access")
def mock_model_access(request: Request, mode: str):
    """Change simulated funding without touching a real provider."""
    cfg = config()
    if not _mock_enabled(cfg):
        raise HTTPException(404, "Not found")
    if request.headers.get("origin") != cfg.origin:
        raise HTTPException(403, "Request origin is not authorized.")
    if request.client is None or request.client.host not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(403, "Mock authentication requires a loopback client.")
    principal = resolve_session(_raw_session(request, cfg))
    if principal is None or not principal.subject.startswith("mock:"):
        raise HTTPException(401, "Choose a mock member first.")
    if mode not in {"personal", "sponsored"}:
        raise HTTPException(400, "Unknown mock funding mode.")
    _persist_user_state(cfg, principal)
    try:
        set_model_access(principal.subject, mode)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    return {"mode": mode, "simulated": True}


@router.post("/mock/select")
def mock_select(request: Request, identity: str):
    cfg = config()
    if not _mock_enabled(cfg):
        raise HTTPException(404, "Not found")
    if identity not in (*_MOCK_IDENTITIES, "guest"):
        raise HTTPException(400, "Unknown mock identity")
    # Do not allow a cross-origin page to switch the active local identity.
    if request.headers.get("origin") != cfg.origin:
        raise HTTPException(403, "Request origin is not authorized.")
    # Never accept mock identity changes through a remote-facing listener.
    if request.client is None or request.client.host not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(403, "Mock authentication requires a loopback client.")
    window_id = _window_id(request)
    old = _raw_session(request, cfg)
    previous_denied = request.cookies.get(_cookie_name(DENIED_COOKIE, cfg))
    with _db(cfg) as db:
        db.execute("BEGIN IMMEDIATE")
        if old:
            login_sessions.revoke(db, old, _now())
        if previous_denied:
            db.execute("DELETE FROM denied_access WHERE token_hash=?", (_hash(previous_denied),))
        response = Response(status_code=204)
        _clear_window_session(response, cfg, window_id)
        _clear_session_proof(response, cfg, old)
        if window_id and old and _window_session(request, cfg, None) == old:
            _clear_window_session(response, cfg, None)
        _clear_cookie(response, cfg, DENIED_COOKIE)
        if identity != "guest":
            email, role = _MOCK_IDENTITIES[identity]
            if role is None:
                denied_token = secrets.token_urlsafe(32)
                db.execute(
                    "INSERT INTO denied_access(token_hash,email,subject,expires_at) VALUES(?,?,?,?)",
                    (_hash(denied_token), email, "mock:" + identity, _now() + DENIED_SECONDS),
                )
                response.set_cookie(
                    _cookie_name(DENIED_COOKIE, cfg),
                    denied_token,
                    **_cookie_options(cfg, DENIED_COOKIE, max_age=DENIED_SECONDS),
                )
            else:
                subject = "mock:" + identity
                raw = secrets.token_urlsafe(32)
                db.execute(
                    "INSERT INTO identities(subject,email,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(subject) DO UPDATE SET email=excluded.email,updated_at=excluded.updated_at",
                    (subject, email, _now()),
                )
                db.execute(
                    "INSERT INTO grants(kind,value,role,active,updated_at) VALUES('email',?,?,1,?) "
                    "ON CONFLICT(kind,value) DO UPDATE SET role=excluded.role,active=1,updated_at=excluded.updated_at",
                    (email, role, _now()),
                )
                _upsert_user_state(db, subject, email, role, None, 0, "personal")
                if _local_sponsored_test_mode(cfg):
                    eligible = _sponsorship_eligibility_in_db(db, cfg, subject, email, role)
                    if eligible:
                        db.execute(
                            "UPDATE user_state SET sponsorship_eligible=1,model_access='sponsored' WHERE subject=? AND access_active=1",
                            (subject,),
                        )
                    db.execute(
                        """CREATE TABLE IF NOT EXISTS mock_providers (
                            subject TEXT PRIMARY KEY, scenario TEXT NOT NULL,
                            updated_at INTEGER NOT NULL
                        )"""
                    )
                    db.execute(
                        """INSERT INTO mock_providers(subject,scenario,updated_at)
                        VALUES(?, 'connected', ?) ON CONFLICT(subject) DO UPDATE SET
                        scenario='connected',updated_at=excluded.updated_at""",
                        (subject, _now()),
                    )
                login_sessions.issue(db, raw, subject, email, _now(), persistent=True)
                response.set_cookie(
                    _session_cookie_name(cfg, window_id),
                    raw,
                    **_cookie_options(cfg, SESSION_COOKIE, max_age=login_sessions.ABSOLUTE_SECONDS),
                )
                if window_id:
                    # A fresh browser window starts from the last successful
                    # sign-in, not from an arbitrary account's scoped cookie.
                    response.set_cookie(
                        _session_cookie_name(cfg, None),
                        raw,
                        **_cookie_options(
                            cfg, SESSION_COOKIE, max_age=login_sessions.ABSOLUTE_SECONDS
                        ),
                    )
    return response


@router.post("/window/adopt")
def adopt_window_session(request: Request):
    """Pin a new browser window to the latest login without sharing later switches.

    The same-origin POST consumes only HttpOnly cookies. It never accepts an
    identity, subject, token, or email from frontend JavaScript.
    """
    cfg = config()
    if not cfg.enabled or cfg.error:
        return JSONResponse({"scoped": False, "adopted": False})
    window_id = request.headers.get("x-sigma-window", "")
    if not _WINDOW_ID.fullmatch(window_id):
        raise HTTPException(400, "Invalid window identity.")
    response = JSONResponse({"scoped": True, "adopted": False})
    response.headers["Cache-Control"] = "no-store"
    scoped = _window_session(request, cfg, window_id)
    if scoped:
        # An expired or revoked scoped account must reauthenticate; it
        # must never silently adopt a different browser-profile account.
        return response
    latest = _window_session(request, cfg, None)
    if not latest or resolve_session(latest) is None:
        return response
    now = _now()
    with _db(cfg) as db:
        db.execute("BEGIN IMMEDIATE")
        source = login_sessions.lookup(db, latest, now)
        if source is None:
            return response
        role = _session_role_in_db(db, cfg, source["subject"], source["email"])
        if role is None and not (cfg.local and source["created_at"] is None):
            return response
        raw = secrets.token_urlsafe(32)
        login_sessions.issue(
            db,
            raw,
            source["subject"],
            source["email"],
            now,
            persistent=source["created_at"] is not None,
            inherited=source,
        )
    ttl = max(1, source["expires_at"] - now)
    adopted = JSONResponse({"scoped": True, "adopted": True})
    adopted.headers["Cache-Control"] = "no-store"
    adopted.set_cookie(
        _session_cookie_name(cfg, window_id),
        raw,
        **_cookie_options(cfg, SESSION_COOKIE, max_age=ttl),
    )
    return adopted


def _provider_connector_status(request: Request, cfg: Config) -> dict[str, Any]:
    """UI availability is independent of registered execution authority."""
    from sigma import personal_browser
    from sigma.setup_configuration import local_gemini_prerequisites

    available = (
        (not cfg.enabled or cfg.local)
        and not _mock_enabled(cfg)
        and not personal_browser.enabled()
        and not _local_sponsored_test_mode(cfg)
    )
    if not available:
        return {"provider_connector_available": False, "provider_registration_ready": False}
    ready = (
        cfg.local
        and not cfg.error
        and getattr(request.app.state, "provider_ui_version", None) == 2
        and getattr(request.app.state, "provider_registration_enabled", False) is True
        and callable(getattr(request.app.state, "registered_execution_budget_policy", None))
        and callable(getattr(request.app.state, "registered_workspace_budget_policy", None))
    )
    missing: list[str] = []
    if not ready:
        missing.extend(issue.variable for issue in local_gemini_prerequisites())
        # The runtime can also detect storage failures after static setup checks.
        if cfg.enabled and cfg.database is None:
            missing.append("SIGMA_CLOUD_AUTH_HOME")
        if cfg.enabled and not cfg.client_secret:
            missing.append("GOOGLE_OIDC_CLIENT_SECRET")
    return {
        "provider_connector_available": True,
        "provider_registration_ready": ready,
        "provider_connector_setup_missing": list(dict.fromkeys(missing)),
        **({"provider_ui_version": 2} if ready else {}),
        **(
            {"provider_execution_mode": "legacy"}
            if cfg.local
            and not cfg.error
            and not getattr(request.app.state, "provider_registration_enabled", False)
            and os.environ.get("SIGMA_LOCAL_REGISTERED_EXECUTION", "") != "1"
            else {}
        ),
    }


@router.get("/status")
def status(request: Request, response: Response):
    cfg = config()
    connector_status = _provider_connector_status(request, cfg)
    _clear_orphaned_proofs(request, response, cfg)
    # --prod previews this notice on localhost without changing any hosted
    # authentication, server origin, provider routing, or spending behavior.
    personal_chatgpt_notice_preview = cfg.local and os.environ.get(
        "SIGMA_LOCAL_HOSTED_NOTICE_PREVIEW", ""
    ).strip().casefold() in {"1", "true", "yes"}
    personal_chatgpt_notice_enabled = (
        cfg.enabled
        and (not cfg.local or personal_chatgpt_notice_preview)
        and os.environ.get("SIGMA_CLOUD_PERSONAL_CHATGPT_NOTICE_ENABLED", "").strip().casefold()
        in {"1", "true", "yes"}
    )
    personal_browser_lab_configured = (
        cfg.enabled
        and not cfg.error
        and bool(os.environ.get("SIGMA_PERSONAL_BROWSER_BROKER_SOCKET", ""))
        and (
            (
                cfg.local
                and os.environ.get("SIGMA_PERSONAL_BROWSER_LAB_ENABLED", "") == "1"
                and os.environ.get("SIGMA_AUTH_POC_REAL_SIGNIN") != "1"
            )
            or hosted_personal_enabled()
        )
    )
    local_setup_missing = []
    if not cfg.enabled or cfg.local:
        # Managed setup persists the secret in a protected file, not a
        # plaintext environment variable. Use the effective secret contract.
        try:
            oidc_secret = secret_value("GOOGLE_OIDC_CLIENT_SECRET")
        except SecretConfigurationError:
            oidc_secret = None
        local_setup_missing = [
            key
            for key, present in (
                ("GOOGLE_OIDC_CLIENT_ID", os.environ.get("GOOGLE_OIDC_CLIENT_ID", "").strip()),
                ("GOOGLE_OIDC_CLIENT_SECRET", oidc_secret),
                (
                    "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL",
                    os.environ.get("SIGMA_CLOUD_ADMIN_CONTACT_EMAIL", "").strip(),
                ),
            )
            if not present
        ]
    try:
        principal = (
            resolve_session(_raw_session(request, cfg)) if cfg.enabled and not cfg.error else None
        )
    except (sqlite3.Error, OSError, RuntimeError):
        return {
            **connector_status,
            "enabled": cfg.enabled,
            "ready": False,
            "local_setup_missing": local_setup_missing,
            "authenticated": False,
            "user": None,
            "personal_chatgpt_notice_enabled": personal_chatgpt_notice_enabled,
            "personal_chatgpt_notice_preview": personal_chatgpt_notice_preview,
        }
    account = None
    provider_epoch = None
    if principal is not None:
        try:
            raw = _raw_session(request, cfg)
            if (
                raw
                and principal.role in {"member", "admin"}
                and not principal.subject.startswith(("local-admin:", "mock:"))
            ):
                provider_epoch = _provider_session_generation(raw)
            if raw and principal.role in {"member", "admin"}:
                renewed = None
                with _db(cfg) as db:
                    due = login_sessions.renewal_due(db, raw, _now())
                    if due:
                        db.execute("BEGIN IMMEDIATE")
                        row = login_sessions.lookup(db, raw, _now())
                        if row is not None and _session_role_in_db(
                            db, cfg, row["subject"], row["email"]
                        ) in {"member", "admin"}:
                            renewed = login_sessions.renew(db, raw, _now())
                if renewed is not None:
                    proof, expires = renewed
                    response.set_cookie(
                        _proof_cookie_name(cfg, raw),
                        proof,
                        **_cookie_options(cfg, SESSION_COOKIE, max_age=max(1, expires - _now())),
                    )
            if principal.role == "guest":
                with _db(cfg) as db:
                    invitation = db.execute(
                        "SELECT status FROM invitation_requests WHERE subject=?",
                        (principal.subject,),
                    ).fetchone()
                account = {
                    "identity": {"email": principal.email, "verified": True},
                    "access": {"status": "uninvited", "role": "guest"},
                    "workspace": {"available": False, "id": None},
                    "model_access": {"mode": "personal", "connection": "disconnected"},
                    "sponsorship": {"eligible": False, "forced": False},
                    "invitation_welcome_pending": False,
                    "invitation_status": invitation["status"] if invitation else None,
                }
            else:
                account = _persist_user_state(cfg, principal)
        except (sqlite3.Error, OSError, RuntimeError):
            return {
                **connector_status,
                "enabled": cfg.enabled,
                "ready": False,
                "local_setup_missing": local_setup_missing,
                "authenticated": False,
                "user": None,
                "account": None,
                "admin_contact_email": None,
                "target": "local" if cfg.local else "hosted" if cfg.enabled else "local",
                "personal_chatgpt_notice_enabled": personal_chatgpt_notice_enabled,
                "personal_chatgpt_notice_preview": personal_chatgpt_notice_preview,
            }
    container_browser = (
        os.environ.get("SIGMA_LOCAL_PERSONAL_UI_MODE") == "container"
        if cfg.local
        else hosted_personal_enabled()
    )
    personal_browser_ui_mode = "container" if container_browser else "external"
    return {
        "enabled": cfg.enabled,
        "mock_auth": _mock_enabled(cfg),
        "mock_identity": bool(
            principal and _mock_enabled(cfg) and principal.subject.startswith("mock:")
        ),
        "sponsored_test_mode": _local_sponsored_test_mode(cfg),
        "ready": not cfg.error if cfg.enabled else True,
        # Names only: the setup panel can explain missing local prerequisites
        # without ever returning OAuth secrets or the configured admin email.
        "local_setup_missing": local_setup_missing,
        "authenticated": principal is not None,
        "user": principal.public() if principal else None,
        "provider_session_generation": provider_epoch,
        **connector_status,
        "account": account,
        "admin_contact_email": cfg.admin_contact_email if cfg.enabled and not cfg.error else None,
        "target": "local" if cfg.local else "hosted" if cfg.enabled else "local",
        # Source of truth for how the ChatGPT sign-in is presented.
        "personal_browser_ui_mode": personal_browser_ui_mode,
        "personal_chatgpt_notice_enabled": personal_chatgpt_notice_enabled,
        "personal_chatgpt_notice_preview": personal_chatgpt_notice_preview,
        "personal_browser_lab_enabled": bool(
            personal_browser_lab_configured
            and principal is not None
            and principal.role in {"admin", "member"}
            and not principal.subject.startswith("mock:")
        ),
    }


@router.get("/local-sponsored-allowance")
def local_sponsored_allowance(request: Request):
    """Return the signed-in sponsored account's real local ledger balance."""
    cfg = config()
    if not cfg.local or cfg.error:
        raise HTTPException(404, "Not found")
    if request.client is None or request.client.host not in {"127.0.0.1", "::1", "localhost"}:
        raise HTTPException(403, "Local sponsored preview requires a loopback client.")
    principal = resolve_session(_raw_session(request, cfg))
    if principal is None:
        raise HTTPException(401, "Sign in with an eligible account to view its allowance.")
    account = _persist_user_state(cfg, principal)
    if not account["sponsorship"]["eligible"]:
        raise HTTPException(403, "This account has no sponsored allowance configured.")
    from sigma import cloud_research

    try:
        budget = cloud_research.snapshot()
    except cloud_research.CloudResearchUnavailable as exc:
        raise HTTPException(503, "Sponsored allowance ledger is unavailable.") from exc
    return {**budget, "local_preview": True, "simulated": False}


def _safe_login_return_to(value: str) -> str | None:
    """Allow only a project-page continuation; reject external/open redirects."""
    from urllib.parse import parse_qs, urlencode, urlsplit

    if not value or len(value) > 4096:
        return None
    parsed = urlsplit(value)
    if parsed.scheme or parsed.netloc or parsed.path != "/project" or parsed.fragment:
        return None
    try:
        query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=8)
    except ValueError:
        return None
    paths = query.get("path", [])
    if len(paths) != 1 or not paths[0] or len(paths[0]) > 2048:
        return None
    target = {"path": paths[0]}
    for key in ("reveal_session", "reveal_paper"):
        values = query.get(key, [])
        if values:
            if (
                len(values) != 1
                or not 1 <= len(values[0]) <= 128
                or re.fullmatch(r"[A-Za-z0-9_-]+", values[0]) is None
            ):
                return None
            target[key] = values[0]
    if not any(key in target for key in ("reveal_session", "reveal_paper")) and query.get(
        "resume_play", []
    ) == ["1"]:
        target["resume_play"] = "1"
    return "/project?" + urlencode(target)


@router.get("/login")
def login(
    request: Request,
    invite: bool = False,
    return_to: str = "",
    window_id: str = "",
):
    cfg = config()
    if window_id and not _WINDOW_ID.fullmatch(window_id):
        raise HTTPException(400, "Invalid window identity.")
    if not cfg.enabled:
        return RedirectResponse("/")
    if cfg.error or not cfg.origin:
        raise HTTPException(503, "Cloud authentication is not ready.")
    oauth_missing = [
        key
        for key, value in (
            ("GOOGLE_OIDC_CLIENT_ID", cfg.client_id),
            ("GOOGLE_OIDC_CLIENT_SECRET", cfg.client_secret),
        )
        if not value
    ]
    if oauth_missing:
        raise HTTPException(
            503,
            "Google sign-in is not configured. Set "
            + " and ".join(oauth_missing)
            + " and restart SIGMA.",
        )
    state, nonce, verifier = (
        secrets.token_urlsafe(32),
        secrets.token_urlsafe(32),
        secrets.token_urlsafe(48),
    )
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    denied_cookie = request.cookies.get(_cookie_name(DENIED_COOKIE, cfg))
    with _db(cfg) as db:
        if denied_cookie:
            db.execute("DELETE FROM denied_access WHERE token_hash=?", (_hash(denied_cookie),))
        # A transient OAuth failure must not revoke an already verified session.
        # Revoke the old cookie only on a completed replacement sign-in.
        db.execute("DELETE FROM flows WHERE expires_at<=?", (_now(),))
        db.execute(
            "INSERT INTO flows(state_hash,nonce,verifier,expires_at,return_to,window_id) VALUES(?,?,?,?,?,?)",
            (
                _hash(state),
                nonce,
                verifier,
                _now() + FLOW_SECONDS,
                _safe_login_return_to(return_to),
                window_id or None,
            ),
        )
    params = {
        "client_id": cfg.client_id,
        "redirect_uri": cfg.origin + "/api/cloud-auth/callback",
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "access_type": "online",
        "prompt": "select_account",
    }
    response = RedirectResponse(
        "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params), status_code=302
    )
    response.set_cookie(
        _cookie_name(FLOW_COOKIE, cfg),
        state,
        **_cookie_options(cfg, FLOW_COOKIE, max_age=FLOW_SECONDS),
    )
    if invite:
        response.set_cookie(
            _cookie_name(INVITE_INTENT_COOKIE, cfg),
            state,
            **_cookie_options(cfg, INVITE_INTENT_COOKIE, max_age=FLOW_SECONDS),
        )
    else:
        _clear_cookie(response, cfg, INVITE_INTENT_COOKIE)
    _clear_cookie(response, cfg, DENIED_COOKIE)
    # Preserve the current browser session if Google's first redirect or
    # callback fails. Successful replacement or explicit logout clears it.
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/mail/cli-bridge-ready")
def local_cli_mail_bridge_ready(request: Request, state: str = ""):
    """Only a loopback local backend can acknowledge a private CLI OAuth handoff."""
    cfg = config()
    if (
        not cfg.local
        or cfg.error
        or cfg.database is None
        or request.client is None
        or request.client.host not in {"127.0.0.1", "::1", "localhost"}
    ):
        raise HTTPException(404, "Not found.")
    from sigma.local_gmail_cli_bridge import ready_proof

    proof = ready_proof(cfg.database.parent, state)
    response = JSONResponse({"ready": bool(proof), "protocol": 1, "proof": proof})
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/callback")
async def callback(
    request: Request,
    state: str = "",
    code: str = "",
    error: str = "",
):
    cfg = config()
    if not cfg.enabled or cfg.error or not cfg.origin or not cfg.client_id or not cfg.client_secret:
        raise HTTPException(503, "Cloud authentication is not ready.")
    if (
        cfg.local
        and cfg.database is not None
        and request.client is not None
        and request.client.host in {"127.0.0.1", "::1", "localhost"}
        and state
    ):
        from sigma.local_gmail_cli_bridge import receive

        if receive(cfg.database.parent, state, code=code, error=error):
            result = Response(
                content=(
                    "<!doctype html><meta charset='utf-8'><title>SIGMA Gmail</title>"
                    "<p>Google responded to the SIGMA CLI. Return to your terminal.</p>"
                ),
                media_type="text/html",
            )
            result.headers["Cache-Control"] = "no-store"
            result.headers["Content-Security-Policy"] = "default-src 'none'"
            result.headers["X-Content-Type-Options"] = "nosniff"
            return result
    flow_cookie = request.cookies.get(_cookie_name(FLOW_COOKIE, cfg))
    denied_cookie = request.cookies.get(_cookie_name(DENIED_COOKIE, cfg))
    session_cookie = None
    if (
        error
        or not state
        or not code
        or not flow_cookie
        or not hmac.compare_digest(state, flow_cookie)
    ):
        raise HTTPException(400, "Sign-in could not be verified.")
    with _db(cfg) as db:
        flow = db.execute(
            "SELECT nonce,verifier,expires_at,return_to,window_id FROM flows WHERE state_hash=?",
            (_hash(state),),
        ).fetchone()
    if not flow or flow["expires_at"] <= _now():
        raise HTTPException(400, "Sign-in has expired. Please try again.")
    session_cookie = _window_session(request, cfg, flow["window_id"])
    old_admission = _admitted_selector(session_cookie, resolve_session(session_cookie))
    try:
        async with httpx.AsyncClient(timeout=8, trust_env=False, follow_redirects=False) as client:
            # Discovery and JWKS are safe to retry. Load them before consuming
            # Google's one-time authorization code at the token endpoint.
            jwks = await _google_oidc_keys(client)
            with _db(cfg) as db:
                consumed = db.execute(
                    "DELETE FROM flows WHERE state_hash=? AND expires_at>?",
                    (_hash(state), _now()),
                ).rowcount
            if consumed != 1:
                raise HTTPException(400, "Sign-in has expired or was already used.")
            token_response = await client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": cfg.client_id,
                    "client_secret": cfg.client_secret,
                    "redirect_uri": cfg.origin + "/api/cloud-auth/callback",
                    "grant_type": "authorization_code",
                    "code_verifier": flow["verifier"],
                },
            )
            token_response.raise_for_status()
            token_data = token_response.json()
            if not isinstance(token_data, dict):
                raise TypeError("Invalid token response")
            id_token = token_data.get("id_token")
            if not isinstance(id_token, str) or len(id_token) > 16384:
                raise ValueError("Missing ID token")
            try:
                key = _google_signing_key_from_set(jwks, id_token)
            except ValueError:
                # Refresh once if Google rotated keys after our cached fetch.
                key = _google_signing_key_from_set(
                    await _google_oidc_keys(client, force_refresh=True), id_token
                )
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=cfg.client_id,
            issuer=list(GOOGLE_ISSUERS),
            options={"require": ["iss", "aud", "exp", "iat", "sub", "nonce"]},
        )
        if claims.get("aud") != cfg.client_id or (
            claims.get("azp") is not None and claims.get("azp") != cfg.client_id
        ):
            raise ValueError("Invalid audience")
        if not hmac.compare_digest(str(claims.get("nonce", "")), flow["nonce"]):
            raise ValueError("Invalid nonce")
        if claims.get("email_verified") is not True:
            raise ValueError("Unverified email")
        email = _normalize_email(claims.get("email", ""))
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject or len(subject) > 255:
            raise ValueError("Invalid subject")
    except (httpx.HTTPError, jwt.PyJWTError, ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(401, "Google sign-in could not be verified.") from None
    invite_intent = request.cookies.get(_cookie_name(INVITE_INTENT_COOKIE, cfg)) == state
    auto_domain_member = False
    with _db(cfg) as db:
        role = _authorization_in_db(db, cfg, subject, email)
        if role is None and email not in {_bootstrap_admin_email(db, cfg), cfg.admin_contact_email}:
            auto_domain_member = _materialize_domain_member(db, subject, email)
            if auto_domain_member:
                role = _authorization_in_db(db, cfg, subject, email)
        if role is None:
            role = _session_role_in_db(db, cfg, subject, email)
    if not role:
        if cfg.local:
            # Local Google identity is independent of invitation membership.
            # role=guest keeps all member and research routes denied below.
            raw = secrets.token_urlsafe(32)
            with _db(cfg) as db:
                if old_admission is not None:
                    login_sessions.revoke_admitted(db, old_admission)
                db.execute(
                    "INSERT INTO identities(subject,email,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(subject) DO UPDATE SET email=excluded.email,updated_at=excluded.updated_at",
                    (subject, email, _now()),
                )
                login_sessions.issue(db, raw, subject, email, _now(), persistent=False)
            response = RedirectResponse("/", status_code=303)
            _clear_session_proof(response, cfg, session_cookie)
            response.set_cookie(
                _session_cookie_name(cfg, flow["window_id"]),
                raw,
                **_cookie_options(cfg, SESSION_COOKIE, max_age=SESSION_SECONDS),
            )
            if flow["window_id"]:
                response.set_cookie(
                    _session_cookie_name(cfg, None),
                    raw,
                    **_cookie_options(cfg, SESSION_COOKIE, max_age=SESSION_SECONDS),
                )
            _clear_cookie(response, cfg, FLOW_COOKIE)
            _clear_cookie(response, cfg, INVITE_INTENT_COOKIE)
            _clear_cookie(response, cfg, DENIED_COOKIE)
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            return response
        denied_token = secrets.token_urlsafe(32)
        with _db(cfg) as db:
            if old_admission is not None:
                login_sessions.revoke_admitted(db, old_admission)
            db.execute("DELETE FROM denied_access WHERE expires_at<=?", (_now(),))
            if denied_cookie:
                db.execute("DELETE FROM denied_access WHERE token_hash=?", (_hash(denied_cookie),))
            db.execute(
                "INSERT INTO denied_access(token_hash,email,subject,expires_at) VALUES(?,?,?,?)",
                (_hash(denied_token), email, subject, _now() + DENIED_SECONDS),
            )
        response = RedirectResponse(
            "/?access=denied&invite=1" if invite_intent else "/?access=denied", status_code=303
        )
        _clear_cookie(response, cfg, FLOW_COOKIE)
        _clear_cookie(response, cfg, INVITE_INTENT_COOKIE)
        # A denied Google attempt in this window must not erase the last
        # successful sign-in from another window in the same browser profile.
        _clear_window_session(response, cfg, flow["window_id"])
        _clear_session_proof(response, cfg, session_cookie)
        response.set_cookie(
            _cookie_name(DENIED_COOKIE, cfg),
            denied_token,
            **_cookie_options(cfg, DENIED_COOKIE, max_age=DENIED_SECONDS),
        )
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response
    # Provision only after the Google subject has passed authorization, before
    # an authenticated session is issued. This creates an empty root and keeps
    # identity/provider concerns out of project path handling.
    workspace_id = None
    authenticated_workspace = None
    from sigma import cloud_workspaces

    if cloud_workspaces.account_scoping_enabled():
        from sigma.cloud_workspaces import WorkspaceUnavailable, workspace_for_subject

        try:
            authenticated_workspace = workspace_for_subject(subject)
            workspace_id = authenticated_workspace.workspace_id
        except WorkspaceUnavailable as exc:
            raise HTTPException(503, "Private workspace is unavailable.") from exc
    return_to = flow["return_to"] or "/"
    guest_token = request.cookies.get(_cookie_name(GUEST_COOKIE, cfg))
    if return_to.startswith("/project?") and guest_token:
        from urllib.parse import parse_qs, urlencode, urlsplit

        from sigma import cloud_workspaces, projects

        guest_workspace = cloud_workspaces.guest_workspace(guest_token, subject=subject)
        if guest_workspace is not None:
            return_query = parse_qs(
                urlsplit(return_to).query, keep_blank_values=True, max_num_fields=8
            )
            requested_paths = return_query.get("path", [])
            try:
                if len(requested_paths) == 1:
                    requested = Path(requested_paths[0]).expanduser().resolve()
                    if requested.is_relative_to(guest_workspace.path):
                        copied_path = projects.copy_project_between_workspaces(
                            requested_paths[0], guest_workspace, authenticated_workspace
                        )
                        return_to = "/project?" + urlencode(
                            {
                                "path": copied_path,
                                **(
                                    {"resume_play": "1"}
                                    if return_query.get("resume_play") == ["1"]
                                    else {}
                                ),
                            }
                        )
            except (projects.ProjectError, cloud_workspaces.WorkspaceUnavailable):
                # Complete sign-in without exposing a guest path to the member
                # workspace. The original guest copy remains intact until expiry.
                return_to = "/?project_resume=unavailable"
    raw = secrets.token_urlsafe(32)
    with _db(cfg) as db:
        if old_admission is not None:
            login_sessions.revoke_admitted(db, old_admission)
        if role == "member" and _materialize_domain_member(db, subject, email):
            auto_domain_member = True
        existing_account = db.execute(
            "SELECT 1 FROM user_state WHERE subject=?", (subject,)
        ).fetchone()
        bootstrap_email = _bootstrap_admin_email(db, cfg)
        bootstrap_identity = email == bootstrap_email or email == cfg.admin_contact_email
        domain = email.rsplit("@", 1)[1]
        explicit_invite = db.execute(
            "SELECT 1 FROM grants WHERE active=1 AND ((kind='email' AND value=?) OR (kind='domain' AND value=?)) LIMIT 1",
            (email, domain),
        ).fetchone()
        newly_invited = (
            existing_account is None
            and role != "admin"
            and not bootstrap_identity
            and explicit_invite is not None
        )
        db.execute(
            "INSERT INTO identities(subject,email,updated_at) VALUES(?,?,?) ON CONFLICT(subject) DO UPDATE SET email=excluded.email,updated_at=excluded.updated_at",
            (subject, email, _now()),
        )
        # Keep verified identity, current authorization, private workspace,
        # and funding eligibility as separate server-owned account attributes.
        # Usage itself remains in the durable cloud-research ledger.
        _upsert_user_state(
            db,
            subject,
            email,
            role,
            workspace_id,
            _sponsorship_eligibility_in_db(db, cfg, subject, email, role),
            "sponsored"
            if not cfg.local and sponsored_access_enabled() and force_sponsored_mode_enabled()
            else "personal",
        )
        if role == "admin":
            db.execute(
                "UPDATE user_state SET invitation_welcome_pending=0 WHERE subject=?",
                (subject,),
            )
        elif newly_invited:
            db.execute(
                "UPDATE user_state SET invitation_welcome_pending=1 WHERE subject=?",
                (subject,),
            )
        login_sessions.issue(db, raw, subject, email, _now(), persistent=True)
    if auto_domain_member:
        try:
            await asyncio.to_thread(
                _deliver_invitation, email, _now(), request_type="auto_approved"
            )
        except RuntimeError:
            # Membership is durable and never rolled back by mail delivery.
            with _db(cfg) as db:
                db.execute(
                    "UPDATE invitation_requests SET notification_error=? WHERE subject=?",
                    ("delivery failed", subject),
                )
    response = RedirectResponse(return_to, status_code=303)
    _clear_session_proof(response, cfg, session_cookie)
    response.set_cookie(
        _session_cookie_name(cfg, flow["window_id"]),
        raw,
        **_cookie_options(cfg, SESSION_COOKIE, max_age=login_sessions.ABSOLUTE_SECONDS),
    )
    if flow["window_id"]:
        # This is the last completed Google sign-in for this browser profile.
        # Existing windows continue using their independent scoped cookies.
        response.set_cookie(
            _session_cookie_name(cfg, None),
            raw,
            **_cookie_options(cfg, SESSION_COOKIE, max_age=login_sessions.ABSOLUTE_SECONDS),
        )
    _clear_cookie(response, cfg, FLOW_COOKIE)
    _clear_cookie(response, cfg, INVITE_INTENT_COOKIE)
    _clear_cookie(response, cfg, DENIED_COOKIE)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.post("/welcome")
def dismiss_invitation_welcome(request: Request):
    """Persist the authenticated user's one-time invitation welcome dismissal."""
    cfg = config()
    principal = getattr(request.state, "cloud_principal", None)
    if not isinstance(principal, Principal):
        raise HTTPException(401, "Authentication required.")
    if request.headers.get("origin") != cfg.origin:
        raise HTTPException(403, "Request origin is not authorized.")
    if not cfg.enabled or cfg.error:
        raise HTTPException(503, "Invitation welcome state is unavailable.")
    with _db(cfg) as db:
        changed = db.execute(
            "UPDATE user_state SET invitation_welcome_pending=0,updated_at=? WHERE subject=? AND access_active=1",
            (_now(), principal.subject),
        ).rowcount
    if changed != 1:
        raise HTTPException(403, "Invitation welcome state is unavailable.")
    return {"dismissed": True}


@router.get("/denied")
def denied_identity(request: Request):
    cfg = config()
    denied_cookie = request.cookies.get(_cookie_name(DENIED_COOKIE, cfg))
    if not cfg.enabled or cfg.error or not denied_cookie or len(denied_cookie) > 128:
        raise HTTPException(404, "No denied sign-in is available.")
    with _db(cfg) as db:
        row = db.execute(
            "SELECT subject,email,expires_at FROM denied_access WHERE token_hash=?",
            (_hash(denied_cookie),),
        ).fetchone()
        if not row or row["expires_at"] <= _now():
            if row:
                db.execute("DELETE FROM denied_access WHERE token_hash=?", (_hash(denied_cookie),))
            raise HTTPException(404, "No denied sign-in is available.")
        # A previously denied Google subject may become authorized after the
        # administrator email or grants change. Do not keep offering an
        # invitation when this verified identity is now eligible to sign in.
        authorized = (
            _authorization_in_db(db, cfg, row["subject"], row["email"]) if row["subject"] else None
        )
        invitation = db.execute(
            "SELECT status FROM invitation_requests WHERE subject=?", (row["subject"],)
        ).fetchone()
    if authorized is not None:
        response = JSONResponse({"identity_available": False, "retry_signin": True})
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response
    response = JSONResponse(
        {
            "identity_available": True,
            "invitation_status": invitation["status"] if invitation else None,
        }
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def email_env(suffix: str, default: str = "") -> str:
    """Resolve shared mail settings; only the local UI may reuse a CLI Gmail grant.

    In local mode a verified CLI Gmail grant takes priority over stale
    environment paths. Hosted SIGMA keeps explicit configured credentials.
    """
    if suffix in {"GMAIL_TOKEN_FILE", "GMAIL_SENDER"} and config().local:
        from sigma.local_gmail_cli_auth import existing_grant

        grant = existing_grant()
        if grant is not None:
            path, sender = grant
            return str(path) if suffix == "GMAIL_TOKEN_FILE" else sender
    if suffix.startswith("GMAIL_"):
        direct = os.environ.get(f"SIGMA_{suffix}")
        if direct is not None:
            return direct.strip()
    modern = os.environ.get(f"SIGMA_EMAIL_{suffix}")
    if modern is not None:
        return modern.strip()
    legacy = os.environ.get(f"SIGMA_INVITATION_{suffix}")
    if legacy is not None:
        return legacy.strip()
    return default


def email_secret(suffix: str) -> str | None:
    """Read a shared mail secret, including _FILE, without unsafe fallback."""
    modern = f"SIGMA_EMAIL_{suffix}"
    legacy = f"SIGMA_INVITATION_{suffix}"
    if modern in os.environ or f"{modern}_FILE" in os.environ:
        return secret_value(modern)
    return secret_value(legacy)


def _notification_admin_recipients(cfg: Config) -> list[str]:
    """Derive active administrators from verified identities and admin grants.

    Explicit active administrator email grants are themselves operator
    authorization; they can receive mail before their first Google sign-in.
    Never trust an applicant-supplied address.
    """
    with _db(cfg) as db:
        verified = db.execute("SELECT subject,email FROM identities").fetchall()
        recipients = {
            str(row["email"])
            for row in verified
            if _authorization_in_db(db, cfg, row["subject"], row["email"]) == "admin"
        }
        # An admin grant is an explicit administrator-approved mailbox even
        # before its first Google sign-in; excluding it would silently miss
        # a newly added administrator's notifications.
        recipients.update(
            str(row["value"])
            for row in db.execute(
                "SELECT value FROM grants WHERE kind='email' AND role='admin' AND active=1"
            )
        )
        # The local --signin shortcut has no Google identity record. The
        # configured operator email remains a trusted local recipient, but
        # hosted notification recipients still require explicit authorization.
        if cfg.local and cfg.admin_contact_email:
            recipients.add(cfg.admin_contact_email)
        return sorted(recipients)


def _deliver_admin_notice(
    subject: str, body: str, *, diagnostic_recipients: list[str] | None = None
) -> None:
    """Deliver administrator mail; CLI may supply a local diagnostic recipient."""
    recipients = (
        diagnostic_recipients
        if diagnostic_recipients is not None
        else _notification_admin_recipients(config())
    )
    if not recipients:
        raise RuntimeError("No verified SIGMA administrator notification recipient is available.")
    from sigma.mail_transport import send_message

    message = EmailMessage()
    message["Subject"] = subject
    message.set_content(body)
    try:
        send_message(message, recipients=recipients)
    except RuntimeError as exc:
        if diagnostic_recipients is not None:
            # Preserve SMTPDeliveryError.state for operator-only CLI diagnostics.
            raise
        raise RuntimeError("Administrator notification could not be delivered.") from exc


class SMTPDeliveryError(RuntimeError):
    """Known no-delivery, partial acceptance, or ambiguous SMTP outcome."""

    def __init__(
        self,
        message: str,
        *,
        state: str,
        accepted_count: int = 0,
        refused_recipients: tuple[str, ...] = (),
    ):
        super().__init__(message)
        self.state = state
        self.accepted_count = accepted_count
        self.refused_recipients = refused_recipients


def send_smtp_message(
    message: EmailMessage, recipients: list[str], *, reply_to: str | None = None
) -> None:
    """Deliver an already-constructed message with the server's existing SMTP account.

    Explicit envelope recipients are Bcc, so the addresses are not disclosed
    to one another. Credentials and provider details never reach the client.
    """
    if not recipients:
        raise SMTPDeliveryError("Email requires a recipient.", state="failed")
    raw_username = email_env("SMTP_USERNAME")
    try:
        username = _normalize_email(raw_username)
        recipients = [_normalize_email(address) for address in recipients]
    except ValueError as exc:
        raise SMTPDeliveryError("SMTP delivery is not configured.", state="failed") from exc
    try:
        password = email_secret("SMTP_PASSWORD")
    except SecretConfigurationError as exc:
        raise SMTPDeliveryError("SMTP delivery is not configured.", state="failed") from exc
    if not password:
        raise SMTPDeliveryError("SMTP delivery is not configured.", state="failed")
    host = email_env("SMTP_HOST", "smtp.gmail.com")
    try:
        port = int(email_env("SMTP_PORT", "587"))
        if not host or not 1 <= port <= 65535:
            raise ValueError("Invalid SMTP configuration")
        message["From"] = username
        message["To"] = username
        message["Bcc"] = ", ".join(recipients)
        if reply_to is not None:
            message["Reply-To"] = _normalize_email(reply_to)
        began_delivery = False
        with smtplib.SMTP(host, port, timeout=10) as client:
            client.ehlo()
            client.starttls(context=ssl.create_default_context())
            client.ehlo()
            client.login(username, password)
            began_delivery = True
            refused = client.send_message(message, from_addr=username, to_addrs=recipients)
            if isinstance(refused, dict) and refused:
                accepted = max(0, len(recipients) - len(refused))
                raise SMTPDeliveryError(
                    "Some recipients were refused by the SMTP server.",
                    state="partial" if accepted else "failed",
                    accepted_count=accepted,
                    refused_recipients=tuple(
                        address for address in recipients if address in refused
                    ),
                )
    except smtplib.SMTPRecipientsRefused as exc:
        raise SMTPDeliveryError(
            "All SMTP recipients were refused.",
            state="failed",
            refused_recipients=tuple(
                address for address in recipients if address in exc.recipients
            ),
        ) from exc
    except SMTPDeliveryError:
        raise
    except (OSError, ValueError, smtplib.SMTPException) as exc:
        raise SMTPDeliveryError(
            "SMTP delivery could not be completed.",
            state="unknown" if locals().get("began_delivery", False) else "failed",
        ) from exc


def _deliver_invitation(email: str, requested_at: int, *, request_type: str = "invitation") -> None:
    """Notify all verified administrators, preserving existing request semantics."""
    title = (
        "SIGMA sponsorship reload request"
        if request_type == "reload"
        else "SIGMA member automatically approved"
        if request_type == "auto_approved"
        else "SIGMA invitation request"
    )
    introduction = (
        "A signed-in SIGMA member requested a sponsored allowance reload.\n\n"
        if request_type == "reload"
        else "Automatically approved via member domain. No administrator action is required.\n\n"
        if request_type == "auto_approved"
        else "A verified Google account requested SIGMA access.\n\n"
    )
    _deliver_admin_notice(
        title,
        introduction + f"Account: {email}\nRequested at (UTC epoch): {requested_at}\n",
    )


def _deliver_feedback(
    feedback_id: str,
    message: str,
    submitted_at: int,
    *,
    account_email: str | None,
    contact_email: str | None,
    diagnostic_recipients: list[str] | None = None,
) -> None:
    """Notification content distinguishes signed-in identity from guest contact."""
    _deliver_admin_notice(
        "New SIGMA feedback",
        (
            f"Feedback ID: {feedback_id}\n"
            f"Submitted at (UTC epoch): {submitted_at}\n"
            f"Verified account: {account_email or 'None (guest)'}\n"
            f"Contact email ({'signed-in Google account' if account_email and contact_email == account_email else 'unverified'}): {contact_email or 'None'}\n\n"
            f"Message:\n{message}\n"
        ),
        diagnostic_recipients=diagnostic_recipients,
    )


class InvitationRequestBody(BaseModel):
    request_type: Literal["invitation", "reload"] = "invitation"


@router.post("/invitation-request")
def request_invitation(
    request: Request, response: Response, body: InvitationRequestBody | None = None
):
    """Record an invitation or an eligible signed-in member's reload request."""
    body = body or InvitationRequestBody()
    cfg = config()
    if not cfg.enabled or cfg.error or not cfg.database:
        raise HTTPException(503, "Invitation requests are temporarily unavailable.")
    denied_cookie: str | None = None
    authenticated: Principal | None = None
    if body.request_type == "reload":
        raw_session = _raw_session(request, cfg)
        principal = resolve_session(raw_session)
        if principal is None:
            raise HTTPException(401, "Sign in with Google before requesting a reload.")
        if principal.role == "admin":
            raise HTTPException(
                403, "Administrators have no individual sponsorship allowance to reload."
            )
        with _db(cfg) as db:
            eligible = db.execute(
                "SELECT 1 FROM user_state WHERE subject=? AND access_active=1 AND sponsorship_eligible=1",
                (principal.subject,),
            ).fetchone()
        if not sponsored_access_enabled() or eligible is None:
            raise HTTPException(403, "This account is not eligible for sponsored reload requests.")
        identity = {"email": principal.email, "subject": principal.subject}
    elif (
        authenticated := resolve_session(_raw_session(request, cfg))
    ) is not None and authenticated.role in {"guest", "member"}:
        identity = {"email": authenticated.email, "subject": authenticated.subject}
    else:
        denied_cookie = request.cookies.get(_cookie_name(DENIED_COOKIE, cfg))
        if not denied_cookie or len(denied_cookie) > 128:
            raise HTTPException(401, "Sign in with Google before requesting an invitation.")
        with _db(cfg) as db:
            identity = db.execute(
                "SELECT email,subject,expires_at FROM denied_access WHERE token_hash=?",
                (_hash(denied_cookie),),
            ).fetchone()
        if not identity or identity["expires_at"] <= _now():
            raise HTTPException(401, "Your verified sign-in expired. Sign in again to continue.")
    now = _now()
    if body.request_type == "invitation" and identity["subject"]:
        with _db(cfg) as db:
            auto_approved = _materialize_domain_member(db, identity["subject"], identity["email"])
            # A second tab may race after the first has committed the
            # individual grant. Do not reopen a reviewed request as pending.
            prior = db.execute(
                "SELECT 1 FROM grants AS g "
                "JOIN invitation_requests AS i ON i.email=g.value AND i.subject=? "
                "WHERE g.kind='email' AND g.value=? AND g.role='member' AND g.active=1 "
                "AND i.status='reviewed' AND EXISTS("
                "SELECT 1 FROM audit WHERE action='domain_auto_member' AND kind='email' "
                "AND value=g.value) LIMIT 1",
                (identity["subject"], identity["email"]),
            ).fetchone()
            duplicate_approval = not auto_approved and prior is not None
            if auto_approved:
                _sync_user_state_in_db(db, cfg)
            token = (
                secrets.token_urlsafe(32)
                if denied_cookie and (auto_approved or duplicate_approval)
                else None
            )
            if token:
                login_sessions.issue(
                    db, token, identity["subject"], identity["email"], now, persistent=True
                )
        if auto_approved or duplicate_approval:
            if token:
                response.set_cookie(
                    _cookie_name(SESSION_COOKIE, cfg),
                    token,
                    **_cookie_options(cfg, SESSION_COOKIE, max_age=login_sessions.ABSOLUTE_SECONDS),
                )
                _clear_cookie(response, cfg, DENIED_COOKIE)
            if auto_approved:
                try:
                    if not (_mock_enabled(cfg) and str(identity["subject"]).startswith("mock:")):
                        _deliver_invitation(identity["email"], now, request_type="auto_approved")
                except RuntimeError:
                    with _db(cfg) as db:
                        db.execute(
                            "UPDATE invitation_requests SET notification_error=? WHERE subject=?",
                            ("delivery failed", identity["subject"]),
                        )
            return {"status": "approved", "duplicate": duplicate_approval}
        if _authorization(cfg, identity["subject"], identity["email"]):
            raise HTTPException(409, "This Google account is already authorized. Sign in again.")
    if (
        body.request_type == "invitation"
        and authenticated is not None
        and authenticated.role == "member"
    ):
        raise HTTPException(409, "This Google account is already authorized.")
    with _db(cfg) as db:
        # Bind to the verified Google subject without relying on browser-supplied identity.
        subject = identity["subject"]
        if subject is None and body.request_type == "invitation":
            assert denied_cookie is not None
            subject = f"legacy-denied:{_hash(denied_cookie)}"
        existing = db.execute(
            "SELECT status,requested_at,notification_started_at,request_type FROM invitation_requests WHERE subject=?",
            (subject,),
        ).fetchone()
        if (
            body.request_type == "reload"
            and existing
            and existing["request_type"] == "reload"
            and existing["status"] in {"pending", "sending", "notified"}
        ):
            return {"status": existing["status"], "duplicate": True}
        if existing and existing["status"] != "pending":
            if existing["status"] == "sending":
                if (
                    existing["notification_started_at"]
                    and existing["notification_started_at"] > now - 60
                ):
                    raise HTTPException(
                        409, "Your request is already being sent. Please wait and retry."
                    )
                db.execute(
                    "UPDATE invitation_requests SET status='pending',notification_started_at=NULL WHERE subject=?",
                    (subject,),
                )
                existing = {"status": "pending", "requested_at": existing["requested_at"]}
            elif body.request_type == "reload":
                db.execute(
                    "UPDATE invitation_requests SET email=?,requested_at=?,status='pending',request_type='reload',notification_started_at=NULL,notification_error=NULL WHERE subject=?",
                    (identity["email"], now, subject),
                )
                existing = None
            elif existing["status"] in {"reviewed", "declined"}:
                # A closed request must not permanently block a user who has
                # since lost access. Active members are rejected above; a
                # guest may submit a fresh request for administrator review.
                existing = None
            else:
                return {"status": existing["status"], "duplicate": True}
        if existing and body.request_type == "reload":
            db.execute(
                "UPDATE invitation_requests SET request_type='reload',email=? WHERE subject=?",
                (identity["email"], subject),
            )
        recent = db.execute(
            "SELECT COUNT(*) AS n FROM invitation_requests WHERE email=? AND requested_at>?",
            (identity["email"], now - 86400),
        ).fetchone()["n"]
        if not existing and recent >= 3:
            raise HTTPException(429, "Too many requests. Please try again later.")
        requested_at = int(existing["requested_at"]) if existing else now
        if not existing:
            db.execute(
                "INSERT INTO invitation_requests(subject,email,requested_at,status,request_type) VALUES(?,?,?,'pending',?) "
                "ON CONFLICT(subject) DO UPDATE SET email=excluded.email,requested_at=excluded.requested_at,status='pending',request_type=excluded.request_type,notification_started_at=NULL,notification_error=NULL",
                (subject, identity["email"], requested_at, body.request_type),
            )
        db.execute(
            "UPDATE invitation_requests SET status='sending',notification_started_at=?,notification_error=NULL WHERE subject=?",
            (now, subject),
        )
    try:
        if not (_mock_enabled(cfg) and str(identity["subject"]).startswith("mock:")):
            _deliver_invitation(identity["email"], requested_at, request_type=body.request_type)
    except RuntimeError:
        with _db(cfg) as db:
            db.execute(
                "UPDATE invitation_requests SET status='pending',notification_started_at=NULL,notification_error=? "
                "WHERE subject=? AND status='sending' AND request_type=?",
                ("delivery failed", subject, body.request_type),
            )
        # The durable request is already recorded and visible to administrators.
        # Notification delivery is best-effort; returning an error here would
        # tell the user to retry an action that has already succeeded.
        return {"status": "pending", "duplicate": bool(existing)}
    with _db(cfg) as db:
        db.execute(
            "UPDATE invitation_requests SET status='notified',notification_started_at=NULL,notification_error=NULL "
            "WHERE subject=? AND status='sending' AND request_type=?",
            (subject, body.request_type),
        )
    return {"status": "notified", "duplicate": bool(existing)}


class InvitationStatusUpdate(BaseModel):
    status: str = Field(pattern="^(reviewed|declined)$")


@router.get("/admin/invitation-requests")
def list_invitation_requests():
    cfg = config()
    with _db(cfg) as db:
        rows = db.execute(
            "SELECT subject,email,requested_at,status,request_type FROM invitation_requests "
            "WHERE status NOT IN ('reviewed','declined') ORDER BY requested_at DESC LIMIT 500"
        ).fetchall()
        grants = db.execute(
            "SELECT kind,value FROM grants WHERE active=1 AND kind IN ('email','domain')"
        ).fetchall()
    active_emails = set()
    active_domains = set()
    for grant in grants:
        try:
            normalized = (
                _normalize_email(grant["value"])
                if grant["kind"] == "email"
                else _normalize_domain(grant["value"])
            )
        except ValueError:
            continue
        (active_emails if grant["kind"] == "email" else active_domains).add(normalized)
    requests = []
    for row in rows:
        email = str(row["email"]).strip().casefold()
        domain = email.rsplit("@", 1)[-1].removesuffix(".")
        if row["request_type"] != "reload" and (email in active_emails or domain in active_domains):
            continue
        requests.append(dict(row))
    return {"requests": requests}


@router.put("/admin/invitation-requests/{subject:path}")
def update_invitation_request(subject: str, body: InvitationStatusUpdate, request: Request):
    cfg = config()
    actor: Principal = request.state.cloud_principal
    if not subject or len(subject) > 255:
        raise HTTPException(404, "Invitation request not found.")
    with _db(cfg) as db:
        result = db.execute(
            "UPDATE invitation_requests SET status=?,notification_error=NULL WHERE subject=?",
            (body.status, subject),
        )
        if not result.rowcount:
            raise HTTPException(404, "Invitation request not found.")
        db.execute(
            "INSERT INTO audit(actor,action,kind,value,at) VALUES(?,?,?,?,?)",
            (actor.email, "invitation_" + body.status, "invitation", subject, _now()),
        )
    return {"status": body.status}


class FeedbackSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)
    contact_email: str | None = Field(default=None, max_length=254)


class FeedbackStatusUpdate(BaseModel):
    status: str = Field(pattern="^(new|reviewed|closed)$")


@router.post("/feedback")
def submit_feedback(body: FeedbackSubmission, request: Request, response: Response):
    """Persist visitor feedback first, then notify administrators best-effort."""
    cfg = config()
    if not cfg.enabled or cfg.error or not cfg.database:
        raise HTTPException(503, "Feedback is temporarily unavailable.")
    message = body.message.strip()
    if not 10 <= len(message) <= 4000 or any(
        ord(character) < 32 and character not in "\n\r\t" for character in message
    ):
        raise HTTPException(422, "Feedback must be 10 to 4,000 characters.")
    contact_email = None
    if body.contact_email is not None:
        try:
            contact_email = _normalize_email(body.contact_email)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    raw_session = _raw_session(request, cfg)
    try:
        principal = resolve_session(raw_session)
    except (sqlite3.Error, OSError, RuntimeError) as exc:
        raise HTTPException(503, "Feedback is temporarily unavailable.") from exc
    # An authenticated Google account is the authoritative reply contact.
    # A browser-supplied contact address must not impersonate that identity.
    if principal:
        contact_email = principal.email

    rate_cookie = request.cookies.get(_cookie_name(FEEDBACK_RATE_COOKIE, cfg))
    set_rate_cookie = not rate_cookie or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", rate_cookie)
    if set_rate_cookie:
        rate_cookie = secrets.token_urlsafe(32)
    assert rate_cookie is not None
    rate_identity = f"subject:{principal.subject}" if principal else f"visitor:{rate_cookie}"
    rate_key = _hash("feedback-rate:" + rate_identity)
    now = _now()
    with _db(cfg) as db:
        db.execute(
            "DELETE FROM feedback_rate_limits WHERE window_started_at<=?",
            (now - FEEDBACK_RATE_SECONDS,),
        )
        limit = db.execute(
            "SELECT window_started_at,request_count FROM feedback_rate_limits WHERE key_hash=?",
            (rate_key,),
        ).fetchone()
        if (
            limit
            and limit["request_count"] >= 5
            and limit["window_started_at"] > now - FEEDBACK_RATE_SECONDS
        ):
            raise HTTPException(429, "Too many feedback submissions. Please try again later.")
        if limit and limit["window_started_at"] > now - FEEDBACK_RATE_SECONDS:
            db.execute(
                "UPDATE feedback_rate_limits SET request_count=request_count+1 WHERE key_hash=?",
                (rate_key,),
            )
        else:
            db.execute(
                "INSERT INTO feedback_rate_limits(key_hash,window_started_at,request_count) VALUES(?,?,1) ON CONFLICT(key_hash) DO UPDATE SET window_started_at=excluded.window_started_at,request_count=1",
                (rate_key, now),
            )
        feedback_id = uuid4().hex
        db.execute(
            "INSERT INTO feedback_requests(id,subject,account_email,contact_email,message,submitted_at,status) VALUES(?,?,?,?,?,?,'new')",
            (
                feedback_id,
                principal.subject if principal else None,
                principal.email if principal else None,
                contact_email,
                message,
                now,
            ),
        )
    if set_rate_cookie:
        response.set_cookie(
            _cookie_name(FEEDBACK_RATE_COOKIE, cfg),
            rate_cookie,
            **_cookie_options(cfg, FEEDBACK_RATE_COOKIE, max_age=FEEDBACK_RATE_SECONDS),
        )
    response.headers["Cache-Control"] = "no-store"
    notification_sent = True
    try:
        _deliver_feedback(
            feedback_id,
            message,
            now,
            account_email=principal.email if principal else None,
            contact_email=contact_email,
        )
    except RuntimeError:
        notification_sent = False
        # Feedback is durable even if Gmail/SMTP is missing or temporarily
        # unavailable. The admin inbox still contains the message.
        with _db(cfg) as db:
            db.execute(
                "UPDATE feedback_requests SET notification_error=? WHERE id=?",
                ("delivery failed", feedback_id),
            )
    result: dict[str, str | bool] = {"status": "received", "id": feedback_id}
    if cfg.local:
        result["email_notification_sent"] = notification_sent
    return result


@router.get("/admin/feedback")
def list_feedback():
    cfg = config()
    with _db(cfg) as db:
        rows = db.execute(
            "SELECT id,account_email,contact_email,message,submitted_at,status FROM feedback_requests ORDER BY submitted_at DESC LIMIT 500"
        ).fetchall()
    return {"feedback": [dict(row) for row in rows]}


@router.put("/admin/feedback/{feedback_id}")
def update_feedback(feedback_id: str, body: FeedbackStatusUpdate, request: Request):
    cfg = config()
    if not re.fullmatch(r"[0-9a-f]{32}", feedback_id):
        raise HTTPException(404, "Feedback not found.")
    actor: Principal = request.state.cloud_principal
    with _db(cfg) as db:
        result = db.execute(
            "UPDATE feedback_requests SET status=? WHERE id=?",
            (body.status, feedback_id),
        )
        if not result.rowcount:
            raise HTTPException(404, "Feedback not found.")
        db.execute(
            "INSERT INTO audit(actor,action,kind,value,at) VALUES(?,?,?,?,?)",
            (actor.email, "feedback_" + body.status, "feedback", feedback_id, _now()),
        )
    return {"status": body.status}


@router.delete("/admin/feedback/{feedback_id}")
def remove_feedback(feedback_id: str, request: Request):
    cfg = config()
    if not re.fullmatch(r"[0-9a-f]{32}", feedback_id):
        raise HTTPException(404, "Feedback not found.")
    actor: Principal = request.state.cloud_principal
    with _db(cfg) as db:
        result = db.execute("DELETE FROM feedback_requests WHERE id=?", (feedback_id,))
        if not result.rowcount:
            raise HTTPException(404, "Feedback not found.")
        db.execute(
            "INSERT INTO audit(actor,action,kind,value,at) VALUES(?,?,?,?,?)",
            (actor.email, "feedback_removed", "feedback", feedback_id, _now()),
        )
    return {"removed": True}


@router.post("/logout")
def logout(request: Request):
    cfg = config()
    window_id = _window_id(request)
    raw = _raw_session(request, cfg)
    admission = getattr(request.state, "login_admission", None)
    if admission is not None and cfg.database:
        with _db(cfg) as db:
            login_sessions.revoke_admitted(db, admission)
    response = Response(status_code=204)
    _clear_window_session(response, cfg, window_id)
    _clear_session_proof(response, cfg, raw)
    if window_id and raw and _window_session(request, cfg, None) == raw:
        # Do not leave a signed-out account available to newly opened windows.
        # Another window's newer sign-in remains untouched.
        _clear_window_session(response, cfg, None)
    return response


class GrantRequest(BaseModel):
    kind: str = Field(pattern="^(email|domain)$")
    value: str = Field(min_length=3, max_length=254)
    role: str = Field(default="member", pattern="^(member|admin)$")
    allowance_usd: float | None = Field(default=None, ge=0.01, le=15.0)


class AllowanceRequest(BaseModel):
    allowance_usd: float | None = Field(default=None, ge=0.01, le=15.0)


class GrantUpdate(BaseModel):
    kind: str = Field(pattern="^(email|domain)$")
    value: str = Field(min_length=3, max_length=254)
    role: str = Field(pattern="^(member|admin)$")
    allowance_usd: float | None = Field(default=None, ge=0.01, le=15.0)


class GrantUpdatesRequest(BaseModel):
    updates: list[GrantUpdate] = Field(min_length=1, max_length=250)


def effective_spending_allowance(email: str, default_usd: float) -> float:
    """Resolve the verified identity's current allowance, never a browser claim."""
    cfg = config()
    normalized = _normalize_email(email)
    if not cfg.enabled or cfg.error:
        raise RuntimeError("Cloud access policy is unavailable.")
    with _db(cfg) as db:
        row = db.execute(
            "SELECT allowance_usd FROM grants WHERE kind='email' AND value=? AND active=1",
            (normalized,),
        ).fetchone()
        if row is not None:
            return float(row["allowance_usd"] if row["allowance_usd"] is not None else default_usd)
        row = db.execute(
            "SELECT allowance_usd FROM grants WHERE kind='domain' AND value=? AND active=1",
            (normalized.rsplit("@", 1)[1],),
        ).fetchone()
        return float(
            row["allowance_usd"] if row and row["allowance_usd"] is not None else default_usd
        )


def _configured_default_allowance() -> float | None:
    from decimal import Decimal, InvalidOperation

    try:
        value = Decimal(os.environ["SIGMA_CLOUD_USER_SPEND_CEILING_USD"])
    except (KeyError, InvalidOperation):
        return None
    if not value.is_finite() or value < Decimal("0.01") or value > Decimal("15.00"):
        return None
    return float(value)


def _admin_spending_snapshot(
    subject: str, allowance: float | None
) -> dict[str, float | int | None]:
    from sigma import cloud_research, cloud_workspaces

    workspace = cloud_workspaces.workspace_for_subject(subject)
    return cloud_research.admin_workspace_spending(workspace.workspace_id, allowance)


def _allowance_in_db(db: sqlite3.Connection, email: str, default: float | None) -> float | None:
    explicit = db.execute(
        "SELECT active,allowance_usd FROM grants WHERE kind='email' AND value=?",
        (email,),
    ).fetchone()
    if explicit is not None:
        if not explicit["active"]:
            return None
        if explicit["allowance_usd"] is not None:
            return float(explicit["allowance_usd"])
        return default
    domain = db.execute(
        "SELECT active,allowance_usd FROM grants WHERE kind='domain' AND value=?",
        (email.rsplit("@", 1)[1],),
    ).fetchone()
    if domain is not None:
        if not domain["active"]:
            return None
        if domain["allowance_usd"] is not None:
            return float(domain["allowance_usd"])
    return default


@router.get("/admin/grants")
def list_grants():
    cfg = config()
    with _db(cfg) as db:
        bootstrap_admin = _bootstrap_admin_email(db, cfg)
        grants = [
            dict(row)
            for row in db.execute(
                "SELECT kind,value,role,active,updated_at,allowance_usd FROM grants ORDER BY kind,value"
            )
        ]
        sessions = db.execute("SELECT * FROM sessions ORDER BY email,expires_at DESC").fetchall()
        active: dict[str, dict[str, object]] = {}
        for session in sessions:
            role = _authorization_in_db(db, cfg, session["subject"], session["email"])
            effective_expiry = login_sessions.expiry(db, session)
            if effective_expiry <= _now():
                db.execute("DELETE FROM sessions WHERE token_hash=?", (session["token_hash"],))
                continue
            if not role:
                # A local verified Guest session is intentional. Opening
                # Administrator Settings must not destroy it while a newer
                # domain grant is awaiting materialization on status refresh.
                if not cfg.local:
                    db.execute("DELETE FROM sessions WHERE token_hash=?", (session["token_hash"],))
                continue
            current = active.get(session["subject"])
            if current is None:
                active[session["subject"]] = {
                    "email": session["email"],
                    "role": role,
                    "expires_at": effective_expiry,
                }
        identities = {
            row["subject"]: row["email"]
            for row in db.execute("SELECT subject,email FROM identities")
        }
        # Include authenticated accounts from before the durable identity index
        # migration when their session is still present.
        for session in sessions:
            identities.setdefault(session["subject"], session["email"])
        default = _configured_default_allowance()
        users: list[dict[str, object]] = []
        for subject, email in identities.items():
            role = _authorization_in_db(db, cfg, subject, email)
            current = active.get(subject)
            allowance = _allowance_in_db(db, email, default) if role and role != "admin" else None
            users.append(
                {
                    "email": email,
                    "role": role or "member",
                    "authorized": role is not None,
                    "status": "active" if current else "authorized" if role else "revoked",
                    "expires_at": current["expires_at"] if current else None,
                    "allowance_usd": allowance,
                    "subject": subject,
                }
            )
    # Identity is server-derived and admin-only; balances come from the same
    # subject-keyed ledger even when the user's session has been revoked.
    for account in users:
        raw_allowance = account["allowance_usd"]
        allowance = (
            float(raw_allowance)
            if isinstance(raw_allowance, int | float) and not isinstance(raw_allowance, bool)
            else None
        )
        account["spending"] = _admin_spending_snapshot(str(account["subject"]), allowance)
        account.pop("subject", None)
    users.sort(key=lambda account: str(account["email"]))
    for grant in grants:
        grant["effective_allowance_usd"] = (
            None
            if grant["role"] == "admin"
            else grant["allowance_usd"]
            if grant["allowance_usd"] is not None
            else _configured_default_allowance()
        )
    return {"grants": grants, "sessions": users, "bootstrap_admin": bootstrap_admin}


@router.post("/admin/grants")
def add_grant(body: GrantRequest, request: Request):
    cfg = config()
    try:
        value = (
            _normalize_email(body.value) if body.kind == "email" else _normalize_domain(body.value)
        )
        if body.kind == "domain" and body.role == "admin":
            raise ValueError("Domains cannot grant administrator access.")
        if body.allowance_usd is not None and not (0.01 <= body.allowance_usd <= 15.0):
            raise ValueError("Allowance must be between $0.01 and the $15 global ceiling.")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    actor: Principal = request.state.cloud_principal
    with _db(cfg) as db:
        db.execute(
            "INSERT INTO grants(kind,value,role,active,updated_at,allowance_usd) VALUES(?,?,?,?,?,?) ON CONFLICT(kind,value) DO UPDATE SET role=excluded.role,active=1,updated_at=excluded.updated_at,allowance_usd=COALESCE(excluded.allowance_usd,grants.allowance_usd)",
            (body.kind, value, body.role, 1, _now(), body.allowance_usd),
        )
        db.execute(
            "INSERT INTO audit(actor,action,kind,value,at) VALUES(?,?,?,?,?)",
            (actor.email, "grant", body.kind, value, _now()),
        )
        _sync_user_state_in_db(db, cfg)
    return {
        "kind": body.kind,
        "value": value,
        "role": body.role,
        "active": True,
        "allowance_usd": body.allowance_usd,
    }


@router.put("/admin/grants/{kind}/{value:path}/allowance")
def update_grant_allowance(kind: str, value: str, body: AllowanceRequest, request: Request):
    cfg = config()
    if kind not in {"email", "domain"}:
        raise HTTPException(422, "Invalid access rule.")
    try:
        normalized = _normalize_email(value) if kind == "email" else _normalize_domain(value)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    actor: Principal = request.state.cloud_principal
    with _db(cfg) as db:
        row = db.execute(
            "SELECT active FROM grants WHERE kind=? AND value=?", (kind, normalized)
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Authorization entry not found.")
        db.execute(
            "UPDATE grants SET allowance_usd=?,updated_at=? WHERE kind=? AND value=?",
            (body.allowance_usd, _now(), kind, normalized),
        )
        db.execute(
            "INSERT INTO audit(actor,action,kind,value,at) VALUES(?,?,?,?,?)",
            (actor.email, "allowance", kind, normalized, _now()),
        )
    return {"kind": kind, "value": normalized, "allowance_usd": body.allowance_usd}


@router.post("/admin/grants/reload/{value:path}")
def reload_member_allowance(value: str, request: Request):
    """Restore one authorized member's allowance without erasing spend history."""
    cfg = config()
    try:
        normalized = _normalize_email(value)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    actor: Principal = request.state.cloud_principal
    with _db(cfg) as db:
        grant = db.execute(
            "SELECT role,active FROM grants WHERE kind='email' AND value=?", (normalized,)
        ).fetchone()
        if not grant or not grant["active"] or grant["role"] != "member":
            raise HTTPException(409, "Reload requires an active member email authorization.")
        identities = db.execute(
            "SELECT subject FROM identities WHERE email=? ORDER BY subject", (normalized,)
        ).fetchall()
        if len(identities) != 1:
            raise HTTPException(
                409,
                "Reload requires exactly one signed-in account for this email authorization.",
            )
        subject = str(identities[0]["subject"])
        role = _authorization_in_db(db, cfg, subject, normalized)
        if role != "member":
            raise HTTPException(409, "This account is not an active member.")
        allowance = _allowance_in_db(db, normalized, _configured_default_allowance())
        if allowance is None:
            raise HTTPException(409, "No sponsored allowance is configured for this account.")
    from sigma import cloud_research, cloud_workspaces

    try:
        workspace = cloud_workspaces.workspace_for_subject(subject)
        reset_at = cloud_research.admin_reload_workspace_allowance(
            workspace.workspace_id, actor.email
        )
    except cloud_research.CloudResearchUnavailable:
        raise HTTPException(503, "The sponsored allowance could not be reloaded safely.") from None
    except cloud_workspaces.WorkspaceUnavailable:
        raise HTTPException(503, "The sponsored allowance could not be reloaded safely.") from None
    with _db(cfg) as db:
        db.execute(
            "INSERT INTO audit(actor,action,kind,value,at) VALUES(?,?,?,?,?)",
            (actor.email, "reload", "email", normalized, _now()),
        )
    return {"email": normalized, "allowance_usd": allowance, "reset_at": reset_at}


@router.put("/admin/grants/updates")
def update_grants(body: GrantUpdatesRequest, request: Request):
    """Validate then atomically persist the administrator's changed grant rows."""
    cfg = config()
    bootstrap_admin = _configured_bootstrap_admin_email(cfg)
    normalized_updates: list[tuple[str, str, str, float | None]] = []
    keys: set[tuple[str, str]] = set()
    for update in body.updates:
        try:
            value = (
                _normalize_email(update.value)
                if update.kind == "email"
                else _normalize_domain(update.value)
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        if update.kind == "domain" and update.role == "admin":
            raise HTTPException(422, "Domains cannot grant administrator access.")
        if update.kind == "email" and value == bootstrap_admin and update.role != "admin":
            raise HTTPException(409, "The configured administrator role cannot be changed here.")
        key = (update.kind, value)
        if key in keys:
            raise HTTPException(422, "An authorization entry may be updated only once per save.")
        keys.add(key)
        normalized_updates.append((update.kind, value, update.role, update.allowance_usd))
    actor: Principal = request.state.cloud_principal
    with _db(cfg) as db:
        for kind, value, _role, _allowance in normalized_updates:
            row = db.execute(
                "SELECT active FROM grants WHERE kind=? AND value=?", (kind, value)
            ).fetchone()
            if row is None or not row["active"]:
                raise HTTPException(409, "A changed authorization entry is no longer active.")
        for kind, value, role, allowance in normalized_updates:
            db.execute(
                "UPDATE grants SET role=?,allowance_usd=?,updated_at=? WHERE kind=? AND value=?",
                (role, allowance, _now(), kind, value),
            )
            db.execute(
                "INSERT INTO audit(actor,action,kind,value,at) VALUES(?,?,?,?,?)",
                (actor.email, "update", kind, value, _now()),
            )
        _sync_user_state_in_db(db, cfg)
    return {"updated": [{"kind": kind, "value": value} for kind, value, _, _ in normalized_updates]}


@router.delete("/admin/grants/{kind}/{value:path}")
def revoke_grant(kind: str, value: str, request: Request):
    cfg = config()
    bootstrap_admin = _configured_bootstrap_admin_email(cfg)
    if kind not in {"email", "domain"}:
        raise HTTPException(422, "Invalid access rule.")
    try:
        normalized = _normalize_email(value) if kind == "email" else _normalize_domain(value)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if kind == "email" and normalized == bootstrap_admin:
        raise HTTPException(409, "The configured administrator cannot be revoked here.")
    actor: Principal = request.state.cloud_principal
    with _db(cfg) as db:
        db.execute("DELETE FROM grants WHERE kind=? AND value=?", (kind, normalized))
        if kind == "email":
            db.execute("DELETE FROM sessions WHERE email=?", (normalized,))
        db.execute(
            "INSERT INTO audit(actor,action,kind,value,at) VALUES(?,?,?,?,?)",
            (actor.email, "revoke", kind, normalized, _now()),
        )
        _sync_user_state_in_db(db, cfg)
    return {"kind": kind, "value": normalized, "active": False}
