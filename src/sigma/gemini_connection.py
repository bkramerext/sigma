"""Independent, user-authorized Gemini Cloud connection; no inference dispatch.

Only trusted request adapters may construct a service for a verified SIGMA
principal. Browser input never supplies the owner or the OAuth client config.
"""

from __future__ import annotations

import asyncio
import base64
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import stat
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractContextManager, asynccontextmanager, contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from sigma import cloud_auth
from sigma.config_secrets import SecretConfigurationError, secret_value
from sigma.personal_vault import Vault, VaultError
from sigma.provider_settings import PMTSlot, ProviderSettings

_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
_TOKEN = "https://oauth2.googleapis.com/token"
_JWKS = "https://www.googleapis.com/oauth2/v3/certs"
_USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"
VERTEX_PUBLISHER_MODELS = "https://aiplatform.googleapis.com/v1beta1/publishers/google/models"
_RESOURCE = "https://cloudresourcemanager.googleapis.com/v3"
_CLOUD_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
_PERMISSIONS = {"aiplatform.endpoints.predict", "serviceusage.services.use"}
_PROJECT = re.compile(r"[a-z][a-z0-9-]{4,28}[a-z0-9]\Z")
_LOCATION = re.compile(r"(?:global|us|eu|[a-z][a-z0-9]*(?:-[a-z0-9]+){1,4})\Z")
_OPAQUE = re.compile(r"[A-Za-z0-9_-]{20,128}\Z")
_FLOW_SECONDS = 600
_PENDING_SECONDS = 900
_MAX_PAGES = 10
_MAX_CONNECTIONS = 32
_OPERATION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
_MAX_OPERATIONS = 512
# The absolute member-session lifetime is 30 days; keep terminal receipts
# longer than any admissible original session (including proof rotation).
_OPERATION_SECONDS = 31 * 24 * 60 * 60
_MAX_TOKEN = 16384


class GeminiConnectionError(RuntimeError):
    """Controlled errors only; never surface Google's response or credentials."""

    def __init__(self, code: str, message: str, diagnostic: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.diagnostic = diagnostic


def _fail(code: str, message: str, diagnostic: str | None = None) -> GeminiConnectionError:
    return GeminiConnectionError(code, message, diagnostic)


def _google_stage(url: str, data: dict[str, str] | None) -> str:
    # Fixed labels only. Never log URLs, request bodies, tokens, or identities.
    if url == _TOKEN:
        return (
            "token refresh"
            if (data or {}).get("grant_type") == "refresh_token"
            else "token exchange"
        )
    if url == _JWKS:
        return "identity signing keys"
    if url == VERTEX_PUBLISHER_MODELS:
        return "Vertex model catalog"
    if url == _USERINFO:
        return "Google account identity"
    if url == _RESOURCE + "/projects:search":
        return "project discovery"
    if url.startswith(_RESOURCE + "/projects/"):
        return "project IAM" if url.endswith(":testIamPermissions") else "project metadata"
    if url.startswith("https://serviceusage.googleapis.com/"):
        return "Vertex API status"
    if url.startswith("https://cloudbilling.googleapis.com/"):
        return "project billing status"
    return "Google Cloud metadata"


_log = logging.getLogger("sigma.gemini.connection")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _opaque(value: Any) -> bool:
    return isinstance(value, str) and bool(_OPAQUE.fullmatch(value))


def _subject(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 255:
        raise _fail("identity_invalid", "Google account identity could not be verified.")
    return value


def _email(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not 3 <= len(value) <= 320
        or "@" not in value
        or any(ord(char) < 33 or ord(char) == 127 for char in value)
    ):
        raise _fail("identity_invalid", "Google account identity could not be verified.")
    return value


def _secret(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > _MAX_TOKEN
        or any(ord(char) < 33 or ord(char) > 126 for char in value)
    ):
        raise _fail("authorization_invalid", "Google authorization could not be verified.")
    return value


@dataclass(frozen=True)
class OAuthConfig:
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str


@dataclass(frozen=True, repr=False)
class GeminiAccess:
    """Server-only, exact inference binding; never serialize this object to a UI."""

    connection_id: str
    credential_generation: str
    account_subject: str
    project_id: str
    location: str
    access_token: str
    expires_at: int


class GeminiService:
    """A per-owner grant store and bounded OAuth/project service.

    The encrypted store uses a distinct namespace from SIGMA identity and
    ChatGPT. A nonblocking, per-owner OS lock fences refresh rotation, one-time
    callback consumption and disconnect across processes, including awaits.
    """

    def __init__(
        self,
        owner_subject: str,
        primary_email: str,
        config: OAuthConfig,
        vault: Vault,
        client: httpx.AsyncClient,
        revalidate: Callable[[], bool] | None = None,
        settings: Callable[[], ProviderSettings] | None = None,
    ) -> None:
        self._owner_subject = owner_subject
        self._settings = settings
        self._owner = _digest("sigma-gemini-owner-v1:" + _subject(owner_subject))[:32]
        self._primary = _email(primary_email)
        self._config = config
        self._vault = vault
        self._client = client
        self._revalidate = revalidate

    def _check_live(self) -> None:
        if self._revalidate is not None and not self._revalidate():
            raise _fail("session_invalid", "The SIGMA session is no longer authorized.")

    @contextmanager
    def _locked(self) -> Iterator[None]:
        try:
            root = self._vault.root.lstat()
            if (
                not stat.S_ISDIR(root.st_mode)
                or root.st_uid != os.geteuid()
                or stat.S_IMODE(root.st_mode) != 0o700
            ):
                raise OSError("unsafe vault")
            fd = os.open(
                self._vault.root / (self._owner + ".lock"),
                os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
                0o600,
            )
            try:
                info = os.fstat(fd)
                if (
                    not stat.S_ISREG(info.st_mode)
                    or info.st_uid != os.geteuid()
                    or stat.S_IMODE(info.st_mode) != 0o600
                ):
                    raise OSError("unsafe lock")
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise _fail(
                        "busy", "Another Gemini connection operation is in progress."
                    ) from None
                yield
            finally:
                os.close(fd)
        except (OSError, VaultError):
            raise _fail(
                "storage_unavailable", "Gemini credential storage is unavailable."
            ) from None

    def _read(self) -> dict[str, Any]:
        state = self._vault.read(self._owner)
        if state is None:
            return {
                "version": 1,
                "browser_epoch_version": 2,
                "client_id": self._config.client_id,
                "accounts": {},
                "connections": {},
            }
        if state.get("version") != 1 or state.get("client_id") != self._config.client_id:
            raise _fail("configuration_changed", "Gemini authorization configuration has changed.")
        if state.get("browser_epoch_version") != 2:
            # Old ephemeral records were bound to a rotating cookie proof.
            # Do not accept them under a different binding algorithm.
            for key in ("flow", "pending", "attempt"):
                state.pop(key, None)
            state["browser_epoch_version"] = 2
        return self._recover_selection(state)

    def _recover_selection(self, state: dict[str, Any]) -> dict[str, Any]:
        """Resolve an encrypted prepared grant using the single SQLite commit receipt.

        All vault readers hold the owner lock. An unknown/rejected receipt
        leaves the old grant and pending authorization intact; an applied
        receipt publishes the exact prepared grant before it can be used.
        """
        prepared = state.get("prepared_selection")
        if prepared is None:
            return state
        if self._settings is None:
            raise _fail("storage_unavailable", "Provider selection recovery is unavailable.")
        store = self._settings()
        try:
            receipt = store.staged_status(
                self._owner_subject,
                prepared["epoch"],
                prepared["operation_id"],
                prepared["binding"],
                expected_identity=prepared["store_identity"],
            )
        except (KeyError, ValueError, sqlite3.Error):
            # A replaced DB or inconsistent receipt cannot prove rollback.
            raise _fail(
                "storage_unavailable", "Provider selection recovery is unavailable."
            ) from None
        if receipt["status"] == "applied":
            key = prepared["connection_id"]
            if receipt.get("connection_id") != key:
                raise _fail("storage_unavailable", "Provider selection recovery is inconsistent.")
            account = prepared["account"]
            state["accounts"][account["subject"]] = account
            state["connections"][key] = prepared["connection"]
            state.pop("pending", None)
        state.pop("prepared_selection")
        self._write(state)
        return state

    def _write(self, state: dict[str, Any]) -> None:
        self._vault.write(self._owner, state)

    def _browser(self, binding: str) -> str:
        # The adapter supplies a verified session/window binding, not a
        # caller-selected value. Never persist the actual session credential.
        if not isinstance(binding, str) or not 20 <= len(binding) <= 4096:
            raise _fail(
                "session_invalid", "Gemini authorization requires a verified browser session."
            )
        epoch = cloud_auth._provider_session_generation(binding)
        return _digest("sigma-gemini-browser-v2:" + self._owner + ":" + epoch)

    def _operation_start(
        self,
        stored: dict[str, Any],
        operation_id: str,
        browser: str,
        action: str,
        payload: list[str],
    ) -> tuple[str, dict[str, Any] | None]:
        self._check_live()
        if not _OPERATION_ID.fullmatch(operation_id):
            raise _fail("operation_invalid", "Invalid Gemini operation identifier.")
        fingerprint = _digest(json.dumps([action, payload], separators=(",", ":")))
        operations = stored.setdefault("operations", {})
        now = time.time()
        for key in list(operations):
            if operations[key]["created_at"] <= now - _OPERATION_SECONDS:
                del operations[key]
        existing = operations.get(operation_id)
        if existing is not None:
            if existing["browser"] != browser or existing["fingerprint"] != fingerprint:
                raise _fail("operation_conflict", "Gemini operation identifier cannot be reused.")
            return fingerprint, dict(existing["receipt"])
        if len(operations) >= _MAX_OPERATIONS:
            raise _fail("operation_limit", "Gemini operation history is full. Try again later.")
        return fingerprint, None

    def _operation_finish(
        self,
        stored: dict[str, Any],
        operation_id: str,
        browser: str,
        fingerprint: str,
        *,
        connection_id: str | None = None,
        error_code: str | None = None,
        live_fenced: bool = False,
    ) -> dict[str, Any]:
        if not live_fenced:
            self._check_live()
        receipt = {"operation_id": operation_id, "status": "applied"}
        if error_code is not None:
            receipt.update(status="rejected", error_code=error_code)
        elif connection_id is not None:
            receipt["connection_id"] = connection_id
        stored["operations"][operation_id] = {
            "browser": browser,
            "fingerprint": fingerprint,
            "created_at": time.time(),
            "receipt": receipt,
        }
        # One encrypted atomic replacement contains both mutation and receipt.
        # A failure after replacement is ambiguous until a subsequent read.
        self._write(stored)
        return receipt

    def operation(self, operation_id: str, browser_binding: str) -> dict[str, Any]:
        browser = self._browser(browser_binding)
        if not _OPERATION_ID.fullmatch(operation_id):
            raise _fail("operation_invalid", "Invalid Gemini operation identifier.")
        with self._locked():
            stored = self._read()
            self._check_live()
            existing = stored.get("operations", {}).get(operation_id)
            if (
                existing is not None
                and existing["browser"] == browser
                and existing["created_at"] > time.time() - _OPERATION_SECONDS
            ):
                return dict(existing["receipt"])
            return {"operation_id": operation_id, "status": "unknown"}

    async def _json(
        self,
        method: str,
        url: str,
        *,
        token: str | None = None,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
        optional: bool = False,
        catalog_project: str | None = None,
    ) -> dict[str, Any] | None:
        headers = {"Accept-Encoding": "identity"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if catalog_project is not None:
            if (
                method != "GET"
                or url != VERTEX_PUBLISHER_MODELS
                or not token
                or not _PROJECT.fullmatch(catalog_project)
            ):
                raise _fail("selection_invalid", "Invalid catalog project scope.")
            headers["X-Goog-User-Project"] = catalog_project
        try:
            async with (
                asyncio.timeout(20),
                self._client.stream(
                    method,
                    url,
                    headers=headers,
                    params=params,
                    data=data,
                    json=body,
                    follow_redirects=False,
                ) as response,
            ):
                status = response.status_code
                diagnostic = f"{_google_stage(url, data)}: HTTP {status}"
                if not 200 <= status < 300:
                    _log.warning("Gemini connection: %s (optional=%s)", diagnostic, optional)
                if optional and status in (403, 404):
                    return None
                if status in (429, 500, 502, 503, 504):
                    raise _fail("temporary", "Google Cloud is temporarily unavailable.", diagnostic)
                if status in (401, 403, 404):
                    raise _fail(
                        "access_denied", "Google Cloud access could not be verified.", diagnostic
                    )
                if status == 400 and url == _TOKEN:
                    raise _fail(
                        "reauthorize",
                        "Gemini authorization expired or was denied. Reconnect Gemini.",
                        diagnostic,
                    )
                if not 200 <= status < 300:
                    raise _fail("request_failed", "Google Cloud rejected the request.", diagnostic)
                # Reject compressed payloads rather than inflate an unbounded
                # chunk. Request identity encoding and enforce the wire limit.
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise _fail("response_invalid", "Google Cloud returned an invalid response.")
                raw = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=65536):
                    if len(raw) + len(chunk) > 2_000_000:
                        raise _fail(
                            "response_invalid", "Google Cloud returned an invalid response."
                        )
                    raw.extend(chunk)
        except (httpx.HTTPError, TimeoutError):
            diagnostic = f"{_google_stage(url, data)}: transport failure"
            _log.warning("Gemini connection: %s", diagnostic)
            raise _fail(
                "temporary", "Google Cloud is temporarily unavailable.", diagnostic
            ) from None
        try:
            value = json.loads(raw)
            if not isinstance(value, dict):
                raise TypeError
        except (ValueError, TypeError, UnicodeError):
            raise _fail("response_invalid", "Google Cloud returned an invalid response.") from None
        return value

    def resume(self, browser_binding: str) -> dict[str, str]:
        """Read an owned staged grant after an ambiguous/busy start, without consent."""
        browser = self._browser(browser_binding)
        with self._locked():
            stored = self._read()
            pending = stored.get("pending")
            if pending and pending["expires_at"] > time.time():
                self._pending(stored, pending["id"], browser)
                return {"pending_id": pending["id"], "account_label": pending["account"]["email"]}
            raise _fail(
                "confirmation_pending",
                "No resumable grant. Return to the original authorization window or select Connect again.",
            )

    async def begin(self, browser_binding: str) -> dict[str, str]:
        browser = self._browser(browser_binding)
        with self._locked():
            stored = self._read()
            pending = stored.get("pending")
            if pending and pending["expires_at"] > time.time():
                if hmac.compare_digest(pending["browser"], browser):
                    return {
                        "pending_id": pending["id"],
                        "account_label": pending["account"]["email"],
                    }
                raise _fail(
                    "confirmation_pending", "Confirm or cancel the pending Gemini account first."
                )
            if pending:
                stored.pop("pending")
                self._write(stored)
            state, nonce, verifier = (
                secrets.token_urlsafe(32),
                secrets.token_urlsafe(32),
                secrets.token_urlsafe(48),
            )
            challenge = (
                base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                .rstrip(b"=")
                .decode()
            )
            stored.pop("attempt", None)
            stored["flow"] = {
                "state_sha256": _digest(state),
                "browser": browser,
                "nonce": nonce,
                "verifier": verifier,
                "expires_at": int(time.time()) + _FLOW_SECONDS,
            }
            self._write(stored)
            params = {
                "client_id": self._config.client_id,
                "redirect_uri": self._config.redirect_uri,
                "response_type": "code",
                "scope": "openid email " + _CLOUD_SCOPE,
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "access_type": "offline",
                "prompt": "select_account consent",
                "login_hint": self._primary,
            }
            return {"authorization_url": _AUTH + "?" + urlencode(params), "state": state}

    def _flow(
        self, stored: dict[str, Any], browser: str, state: str, cookie_state: str
    ) -> dict[str, Any]:
        flow = stored.get("flow")
        if (
            not _opaque(state)
            or not _opaque(cookie_state)
            or not hmac.compare_digest(state, cookie_state)
            or not isinstance(flow, dict)
            or not hmac.compare_digest(flow["state_sha256"], _digest(state))
            or not hmac.compare_digest(flow["browser"], browser)
            or flow["expires_at"] <= time.time()
        ):
            raise _fail("state_invalid", "Gemini authorization expired or could not be verified.")
        return flow

    def cancel_flow(self, browser_binding: str, state: str, cookie_state: str) -> None:
        browser = self._browser(browser_binding)
        with self._locked():
            stored = self._read()
            self._flow(stored, browser, state, cookie_state)
            stored.pop("flow")
            self._write(stored)

    async def _verify_id(self, encoded: str, nonce: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(encoded)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                raise ValueError
            keys = await self._json("GET", _JWKS)
            assert keys is not None
            keyset = jwt.PyJWKSet.from_dict(keys)
            matches = [key for key in keyset.keys if key.key_id == header["kid"]]
            if len(matches) != 1:
                raise ValueError
            claims = jwt.decode(
                encoded,
                matches[0].key,
                algorithms=["RS256"],
                audience=self._config.client_id,
                issuer=["https://accounts.google.com", "accounts.google.com"],
                options={"require": ["iss", "aud", "exp", "iat", "sub", "nonce"]},
            )
            if (
                claims["aud"] != self._config.client_id
                or claims.get("azp", self._config.client_id) != self._config.client_id
                or claims.get("email_verified") is not True
                or not hmac.compare_digest(str(claims["nonce"]), nonce)
            ):
                raise ValueError
            _subject(claims["sub"])
            _email(claims.get("email"))
            return claims
        except (jwt.PyJWTError, ValueError, KeyError, TypeError):
            raise _fail(
                "identity_invalid", "Google account identity could not be verified."
            ) from None

    @staticmethod
    def _credentials(payload: dict[str, Any], previous: str | None = None) -> dict[str, Any]:
        scope = payload.get("scope")
        if (
            (scope is None and previous is None)
            or (
                scope is not None
                and (not isinstance(scope, str) or _CLOUD_SCOPE not in scope.split())
            )
            or str(payload.get("token_type", "")).casefold() != "bearer"
        ):
            raise _fail("consent_required", "Gemini needs Google Cloud authorization.")
        lifetime = payload.get("expires_in")
        if type(lifetime) is not int or not 1 <= lifetime <= 86400:
            raise _fail("authorization_invalid", "Google authorization could not be verified.")
        return {
            "access_token": _secret(payload.get("access_token")),
            "refresh_token": _secret(payload.get("refresh_token", previous)),
            "expires_at": int(time.time()) + lifetime,
        }

    async def _userinfo(self, token: str, subject: str) -> str:
        result = await self._json("GET", _USERINFO, token=token)
        assert result is not None
        if result.get("sub") != subject or result.get("email_verified") is not True:
            raise _fail("identity_invalid", "Google authorization belongs to a different account.")
        return _email(result.get("email"))

    async def finish(
        self,
        browser_binding: str,
        state: str,
        cookie_state: str,
        *,
        code: str = "",
        error: str = "",
    ) -> dict[str, str]:
        browser = self._browser(browser_binding)
        with self._locked():
            stored = self._read()
            flow = self._flow(stored, browser, state, cookie_state)
            # Consume before any one-time code exchange. Denial, timeout or
            # replay cannot mutate an existing confirmed account.
            stored.pop("flow")
            stored["attempt"] = {
                "state_sha256": _digest(state),
                "browser": browser,
                "expires_at": int(time.time()) + _PENDING_SECONDS,
                "status": "denied" if error or not code else "failed",
            }
            self._write(stored)
            if error or not code:
                raise _fail("consent_denied", "Gemini authorization was cancelled or denied.")
            try:
                return await self._complete_authorization(stored, flow, browser, code)
            except GeminiConnectionError as exc:
                stored["attempt"]["error_code"] = exc.code
                if exc.diagnostic:
                    stored["attempt"]["diagnostic"] = exc.diagnostic
                self._write(stored)
                raise

    async def _complete_authorization(
        self, stored: dict[str, Any], flow: dict[str, Any], browser: str, code: str
    ) -> dict[str, str]:
        payload = await self._json(
            "POST",
            _TOKEN,
            data={
                "grant_type": "authorization_code",
                "client_id": self._config.client_id,
                "client_secret": self._config.client_secret,
                "redirect_uri": self._config.redirect_uri,
                "code": _secret(code),
                "code_verifier": flow["verifier"],
            },
        )
        assert payload is not None
        credentials = self._credentials(payload)
        claims = await self._verify_id(_secret(payload.get("id_token")), flow["nonce"])
        subject = claims["sub"]
        email = await self._userinfo(credentials["access_token"], subject)
        if email.casefold() != claims["email"].casefold():
            raise _fail("identity_invalid", "Google account identity could not be verified.")
        self._check_live()
        pending_id = secrets.token_urlsafe(32)
        stored["pending"] = {
            "id": pending_id,
            "browser": browser,
            "expires_at": int(time.time()) + _PENDING_SECONDS,
            "account": {
                "subject": subject,
                "email": email,
                "generation": secrets.token_urlsafe(32),
                **credentials,
            },
        }
        stored["attempt"]["status"] = "project_selection"
        self._write(stored)
        return {"pending_id": pending_id, "account_label": email}

    def status(self, browser_binding: str, attempt_id: str) -> dict[str, str]:
        browser = self._browser(browser_binding)
        if not _opaque(attempt_id):
            raise _fail("state_invalid", "Invalid Gemini authorization attempt.")
        with self._locked():
            stored = self._read()
            for key in ("flow", "attempt"):
                record = stored.get(key)
                if not record or (
                    record["state_sha256"] != _digest(attempt_id)
                    or record["browser"] != browser
                    or record["expires_at"] <= time.time()
                ):
                    continue
                if key == "flow":
                    return {"status": "authorizing"}
                if record["status"] == "project_selection":
                    pending = stored.get("pending")
                    if not pending or pending["expires_at"] <= time.time():
                        break
                    return {
                        "status": "project_selection",
                        "pending_id": pending["id"],
                        "account_label": pending["account"]["email"],
                    }
                result = {"status": record["status"]}
                if record["status"] == "failed" and record.get("error_code"):
                    result["error_code"] = record["error_code"]
                    if record.get("diagnostic"):
                        result["diagnostic"] = record["diagnostic"]
                return result
            return {"status": "expired"}

    async def cancel_attempt(self, browser_binding: str, attempt_id: str) -> dict[str, bool]:
        # Cancellation may race with the popup callback. Check the same
        # browser-bound attempt and cancel either phase atomically.
        browser = self._browser(browser_binding)
        if not _opaque(attempt_id):
            raise _fail("state_invalid", "Invalid Gemini authorization attempt.")
        with self._locked():
            stored = self._read()
            for key in ("flow", "attempt"):
                record = stored.get(key)
                if (
                    not record
                    or record["browser"] != browser
                    or record["state_sha256"] != _digest(attempt_id)
                ):
                    continue
                stored.pop(key)
                if key == "attempt":
                    stored.pop("pending", None)
                self._write(stored)
                return {"cancelled": True, "remote_revoked": False}
            raise _fail("state_invalid", "Gemini authorization attempt is unavailable.")

    def _pending(
        self, stored: dict[str, Any], pending_id: str, browser: str, *, allow_expired: bool = False
    ) -> dict[str, Any]:
        pending = stored.get("pending")
        if (
            not _opaque(pending_id)
            or not isinstance(pending, dict)
            or not hmac.compare_digest(pending["id"], pending_id)
            or not hmac.compare_digest(pending["browser"], browser)
            or (not allow_expired and pending["expires_at"] <= time.time())
        ):
            raise _fail(
                "confirmation_expired", "Gemini account selection expired. Reconnect Gemini."
            )
        return pending

    async def _access_token(self, stored: dict[str, Any], account: dict[str, Any]) -> str:
        if account.get("invalid"):
            raise _fail("reauthorize", "Gemini authorization expired. Reconnect Gemini.")
        # A pending reauthorization can receive the same Google refresh token
        # as the confirmed grant. Keep every alias of that token synchronized
        # under the owner lock without changing its credential generation.
        aliases = [account]
        pending = stored.get("pending", {}).get("account")
        confirmed = stored["accounts"].get(account["subject"])
        for other in (pending, confirmed):
            if (
                other is not None
                and other is not account
                and other["subject"] == account["subject"]
                and other["refresh_token"] == account["refresh_token"]
            ):
                aliases.append(other)
        try:
            if account["expires_at"] > time.time() + 60:
                if not account.get("verification_pending"):
                    return account["access_token"]
                credentials = {
                    key: account[key] for key in ("access_token", "refresh_token", "expires_at")
                }
            else:
                payload = await self._json(
                    "POST",
                    _TOKEN,
                    data={
                        "grant_type": "refresh_token",
                        "client_id": self._config.client_id,
                        "client_secret": self._config.client_secret,
                        "refresh_token": account["refresh_token"],
                    },
                )
                assert payload is not None
                credentials = self._credentials(payload, account["refresh_token"])
                # Persist a rotated token before the subsequent network call;
                # do not expose its access token until subject verification.
                for alias in aliases:
                    alias.update(credentials, verification_pending=True)
                self._write(stored)
            email = await self._userinfo(credentials["access_token"], account["subject"])
        except GeminiConnectionError as exc:
            if exc.code in {
                "reauthorize",
                "access_denied",
                "identity_invalid",
                "consent_required",
                "authorization_invalid",
            }:
                for alias in aliases:
                    alias["invalid"] = True
                self._write(stored)
            raise
        for alias in aliases:
            alias.update(credentials, email=email)
            alias.pop("verification_pending", None)
        self._write(stored)
        return credentials["access_token"]

    async def projects(self, pending_id: str, browser_binding: str) -> dict[str, Any]:
        browser = self._browser(browser_binding)
        with self._locked():
            stored = self._read()
            pending = self._pending(stored, pending_id, browser)
            token = await self._access_token(stored, pending["account"])
            self._check_live()
            self._pending(stored, pending_id, browser)
            projects: dict[str, dict[str, str]] = {}
            seen: set[str] = set()
            cursor = ""
            status = "complete"
            for _ in range(_MAX_PAGES):
                params = {"pageSize": "100", "query": "state:ACTIVE"}
                if cursor:
                    params["pageToken"] = cursor
                result = await self._json(
                    "GET", _RESOURCE + "/projects:search", token=token, params=params, optional=True
                )
                self._check_live()
                self._pending(stored, pending_id, browser)
                if result is None:
                    status = "unavailable"
                    break
                rows = result.get("projects", [])
                if not isinstance(rows, list) or len(rows) > 100:
                    raise _fail(
                        "response_invalid", "Google Cloud returned an invalid project list."
                    )
                for row in rows:
                    if not isinstance(row, dict) or row.get("state") != "ACTIVE":
                        continue
                    project = row.get("projectId")
                    if isinstance(project, str) and _PROJECT.fullmatch(project):
                        label = row.get("displayName")
                        projects[project] = {
                            "project_id": project,
                            "display_name": label[:256] if isinstance(label, str) else project,
                        }
                cursor = result.get("nextPageToken", "")
                if not isinstance(cursor, str) or len(cursor) > 4096 or cursor in seen:
                    raise _fail(
                        "response_invalid", "Google Cloud returned an invalid project cursor."
                    )
                if not cursor:
                    break
                seen.add(cursor)
            else:
                status = "truncated"
            self._check_live()
            self._pending(stored, pending_id, browser)
            return {
                "projects": sorted(projects.values(), key=lambda item: item["project_id"]),
                "discovery_status": status,
                "manual_allowed": True,
                "confirmation_required": True,
            }

    async def _validate_project(self, token: str, project: str) -> dict[str, str]:
        base = _RESOURCE + "/projects/" + project
        permissions = await self._json(
            "POST",
            base + ":testIamPermissions",
            token=token,
            body={"permissions": sorted(_PERMISSIONS)},
        )
        assert permissions is not None
        granted = permissions.get("permissions", [])
        if not isinstance(granted, list) or not all(isinstance(item, str) for item in granted):
            raise _fail("response_invalid", "Google Cloud returned invalid project permissions.")
        if not _PERMISSIONS.issubset(granted):
            raise _fail(
                "project_denied",
                "The Google account lacks Vertex prediction or project usage permission.",
            )
        result = await self._json("GET", base, token=token, optional=True)
        service_state = "unknown"
        if result is not None:
            if result.get("projectId") != project or result.get("state") != "ACTIVE":
                raise _fail("project_denied", "The selected Google Cloud project is not active.")
            name = result.get("name")
            if isinstance(name, str) and re.fullmatch(r"projects/[0-9]{1,30}", name):
                service = await self._json(
                    "GET",
                    "https://serviceusage.googleapis.com/v1/"
                    + name
                    + "/services/aiplatform.googleapis.com",
                    token=token,
                    optional=True,
                )
                if service is not None:
                    if service.get("state") == "DISABLED":
                        raise _fail("vertex_disabled", "Vertex AI is not enabled for this project.")
                    if service.get("state") == "ENABLED":
                        service_state = "enabled"
        billing = await self._json(
            "GET",
            "https://cloudbilling.googleapis.com/v1/projects/" + project + "/billingInfo",
            token=token,
            optional=True,
        )
        billing_state = "unknown"
        if billing is not None:
            if billing.get("billingEnabled") is False:
                raise _fail(
                    "billing_disabled", "Billing is not enabled for this Google Cloud project."
                )
            if billing.get("billingEnabled") is True:
                billing_state = "enabled"
        return {
            "iam": "verified",
            "vertex_api": service_state,
            "billing": billing_state,
            "inference": "unverified",
        }

    @staticmethod
    def _public(stored: dict[str, Any], connection_id: str) -> dict[str, Any]:
        connection = stored["connections"][connection_id]
        account = stored["accounts"][connection["subject"]]
        return {
            "connection_id": connection_id,
            "provider": "gemini",
            "account_label": account["email"],
            "project_id": connection["project_id"],
            "location": connection["location"],
            "status": "reauthorize" if account.get("invalid") else "confirmed",
            "validation": dict(connection["validation"]),
        }

    def connections(self) -> list[dict[str, Any]]:
        with self._locked():
            stored = self._read()
            return [self._public(stored, key) for key in sorted(stored["connections"])]

    async def _pending_catalog(
        self, account: dict[str, Any], token: str, project: str, location: str
    ) -> list[dict[str, Any]]:
        # The shared catalog parser intersects live publisher metadata with
        # reviewed exact model/Thinking capabilities. This is not generation proof.
        from sigma.provider_inventory import _VERTEX_REVISION, _vertex_catalog_rows
        from sigma.provider_routing import CatalogScope

        scope = CatalogScope(
            self._owner_subject,
            "pending-catalog",
            "vertex",
            account["subject"],
            project,
            location,
            account["generation"],
            _VERTEX_REVISION,
        )
        access = GeminiAccess(
            "pending-catalog",
            account["generation"],
            account["subject"],
            project,
            location,
            token,
            account["expires_at"],
        )
        try:
            rows = await _vertex_catalog_rows(scope, self, access)
        except ValueError:
            raise _fail(
                "catalog_unavailable",
                "Google returned an invalid or unavailable Gemini model catalog.",
            ) from None
        return [
            {
                "id": capability.model_id,
                "label": capability.label,
                "efforts": [{"id": effort, "label": label} for effort, label in capability.efforts],
            }
            for capability, evidence in rows
            if evidence.advertised and evidence.health == "available"
        ]

    async def pending_catalog(
        self, pending_id: str, browser_binding: str, project_id: str, location: str
    ) -> list[dict[str, Any]]:
        if not _PROJECT.fullmatch(project_id) or location != "global":
            raise _fail("selection_invalid", "Enter a valid project and supported location.")
        browser = self._browser(browser_binding)
        with self._locked():
            stored = self._read()
            pending = self._pending(stored, pending_id, browser)
            token = await self._access_token(stored, pending["account"])
            await self._validate_project(token, project_id)
            models = await self._pending_catalog(pending["account"], token, project_id, location)
            self._check_live()
            self._pending(stored, pending_id, browser)
            return models

    async def verify_pending_project(
        self, pending_id: str, browser_binding: str, project_id: str, location: str
    ) -> dict[str, str]:
        """Check the staged grant without confirming a connection or selecting a provider."""
        if (
            not isinstance(project_id, str)
            or not _PROJECT.fullmatch(project_id)
            or not isinstance(location, str)
            or len(location) > 64
            or not _LOCATION.fullmatch(location)
        ):
            raise _fail("selection_invalid", "Enter a valid Google Cloud project ID and location.")
        browser = self._browser(browser_binding)
        with self._locked():
            stored = self._read()
            pending = self._pending(stored, pending_id, browser)
            token = await self._access_token(stored, pending["account"])
            self._check_live()
            self._pending(stored, pending_id, browser)
            validation = await self._validate_project(token, project_id)
            self._check_live()
            self._pending(stored, pending_id, browser)
            return validation

    async def confirm(
        self,
        pending_id: str,
        browser_binding: str,
        project_id: str,
        location: str,
        *,
        operation_id: str,
    ) -> dict[str, Any]:
        browser = self._browser(browser_binding)
        with self._locked():
            stored = self._read()
            fingerprint, prior = self._operation_start(
                stored, operation_id, browser, "confirm", [pending_id, project_id, location]
            )
            if prior is not None:
                return prior
            try:
                if (
                    not isinstance(project_id, str)
                    or not _PROJECT.fullmatch(project_id)
                    or not isinstance(location, str)
                    or len(location) > 64
                    or not _LOCATION.fullmatch(location)
                ):
                    raise _fail(
                        "selection_invalid", "Enter a valid Google Cloud project ID and location."
                    )
                pending = self._pending(stored, pending_id, browser)
                account = pending["account"]
                token = await self._access_token(stored, account)
                self._check_live()
                self._pending(stored, pending_id, browser)
                validation = await self._validate_project(token, project_id)
                self._check_live()
                self._pending(stored, pending_id, browser)
                existing = next(
                    (
                        key
                        for key, item in stored["connections"].items()
                        if (item["subject"], item["project_id"], item["location"])
                        == (account["subject"], project_id, location)
                    ),
                    None,
                )
                if existing is None and len(stored["connections"]) >= _MAX_CONNECTIONS:
                    raise _fail("connection_limit", "Disconnect an unused Gemini connection first.")
            except GeminiConnectionError as exc:
                # Only known pre-mutation business failures are definitive.
                # Never manufacture a terminal receipt for failed storage,
                # lost authorization, lock contention or unknown transport.
                if exc.code in {
                    "selection_invalid",
                    "confirmation_expired",
                    "project_denied",
                    "vertex_disabled",
                    "billing_disabled",
                    "connection_limit",
                    "access_denied",
                    "reauthorize",
                }:
                    self._operation_finish(
                        stored, operation_id, browser, fingerprint, error_code=exc.code
                    )
                raise
            key = existing or secrets.token_urlsafe(32)
            stored["accounts"][account["subject"]] = account
            stored["connections"][key] = {
                "subject": account["subject"],
                "project_id": project_id,
                "location": location,
                "validation": validation,
            }
            stored.pop("pending")
            return self._operation_finish(
                stored, operation_id, browser, fingerprint, connection_id=key
            )

    async def confirm_selected(
        self,
        pending_id: str,
        browser_binding: str,
        project_id: str,
        location: str,
        *,
        operation_id: str,
        expected_revision: str,
        commit_fence: Callable[[], AbstractContextManager[None]],
        selection_store: ProviderSettings | None = None,
        slot: PMTSlot = "primary",
        model_id: str | None = None,
        thinking_id: str | None = None,
    ) -> dict[str, Any]:
        """Commit staged credentials and explicit selection via a recoverable prepare.

        The server supplies the role/policy fence; acquire it after the owner
        vault lock, then commit selection and receipt together in SQLite.
        No network await occurs within the role or settings transaction.
        """
        if self._settings is None or self._revalidate is None:
            raise _fail("not_configured", "Transactional Gemini selection is unavailable.")
        if (
            not _OPERATION_ID.fullmatch(operation_id)
            or not _opaque(pending_id)
            or not _PROJECT.fullmatch(project_id)
            or len(location) > 64
            or not _LOCATION.fullmatch(location)
        ):
            raise _fail("selection_invalid", "Enter a valid Google Cloud project ID and location.")
        browser = self._browser(browser_binding)
        epoch = cloud_auth._provider_session_generation(browser_binding)
        intent: list[str | None] = [pending_id, project_id, location, expected_revision]
        if model_id is not None or thinking_id is not None:
            intent.extend(("model", model_id, "thinking", thinking_id))
        if slot != "primary":
            intent.extend(("slot", slot))
        binding = _digest(json.dumps(intent, separators=(",", ":")))
        with self._locked():
            self._check_live()
            stored = self._read()
            recovery_store = self._settings()
            store = selection_store if selection_store is not None else recovery_store
            identity = store.identity()
            if identity != recovery_store.identity() or store._path != recovery_store._path:
                raise _fail("storage_unavailable", "Provider selection storage is inconsistent.")
            if not store.explicit_only:
                raise _fail("not_configured", "Explicit provider selection is unavailable.")
            try:
                prior = store.staged_status(self._owner_subject, epoch, operation_id, binding)
            except ValueError:
                raise _fail(
                    "operation_conflict", "Gemini operation identifier cannot be reused."
                ) from None
            if prior["status"] != "unknown":
                return prior
            pending = self._pending(stored, pending_id, browser)
            account = pending["account"]
            token = await self._access_token(stored, account)
            self._check_live()
            self._pending(stored, pending_id, browser)
            validation = await self._validate_project(token, project_id)
            self._check_live()
            self._pending(stored, pending_id, browser)
            if model_id is not None or thinking_id is not None:
                try:
                    models = await self._pending_catalog(account, token, project_id, location)
                except GeminiConnectionError as exc:
                    # Only failures of the publisher catalog read are safe to
                    # settle here: no vault prepare or selection write has begun.
                    if exc.code not in (
                        "catalog_unavailable",
                        "response_invalid",
                        "request_failed",
                    ):
                        raise
                    models = []
                self._check_live()
                self._pending(stored, pending_id, browser)
                if not any(
                    model["id"] == model_id
                    and any(effort["id"] == thinking_id for effort in model["efforts"])
                    for model in models
                ):
                    # Discovery can change between the read and explicit commit.
                    # This rejection precedes vault prepare and any payer change.
                    # Settle the journal using the same session and intent fence.
                    with commit_fence():
                        self._pending(stored, pending_id, browser)
                        return store.reject_staged_catalog(
                            self._owner_subject, epoch, operation_id, binding
                        )
            key = next(
                (
                    identifier
                    for identifier, item in stored["connections"].items()
                    if (item["subject"], item["project_id"], item["location"])
                    == (account["subject"], project_id, location)
                ),
                None,
            )
            if key is None and len(stored["connections"]) >= _MAX_CONNECTIONS:
                raise _fail("connection_limit", "Disconnect an unused Gemini connection first.")
            key = key or secrets.token_urlsafe(32)
            # Durable prepare contains no visible account or connection change.
            # The prior grant remains in place even for same-subject reauth.
            stored["prepared_selection"] = {
                "epoch": epoch,
                "store_identity": identity,
                "operation_id": operation_id,
                "binding": binding,
                "connection_id": key,
                "account": account,
                "connection": {
                    "subject": account["subject"],
                    "project_id": project_id,
                    "location": location,
                    "validation": validation,
                },
            }
            self._write(stored)
            with commit_fence():
                # No auth revalidation here: the supplied fence holds the
                # already-verified session transaction through the CAS.
                self._pending(stored, pending_id, browser)
                receipt = store.mutate(
                    self._owner_subject,
                    epoch,
                    operation_id,
                    action="select",
                    expected_revision=expected_revision,
                    connection_id=key,
                    verified_connections={key: "gemini"},
                    staged_binding=binding,
                    slot=slot,
                    model_id=model_id,
                    thinking_id=thinking_id,
                )
            self._recover_selection(stored)
            return receipt

    async def cancel(self, pending_id: str, browser_binding: str) -> dict[str, bool]:
        browser = self._browser(browser_binding)
        with self._locked():
            stored = self._read()
            self._pending(stored, pending_id, browser, allow_expired=True)
            stored.pop("pending")
            self._write(stored)
            return {"cancelled": True, "remote_revoked": False}

    async def disconnect(
        self,
        connection_id: str,
        browser_binding: str,
        *,
        operation_id: str,
        expected_revision: str | None = None,
        selection_store: ProviderSettings | None = None,
        commit_fence: Callable[[], AbstractContextManager[None]] | None = None,
    ) -> dict[str, Any]:
        browser = self._browser(browser_binding)
        registered = expected_revision is not None
        if registered != (selection_store is not None) or registered != (commit_fence is not None):
            raise _fail("selection_invalid", "Disconnect selection authority is unavailable.")
        with self._locked():
            stored = self._read()
            payload = [connection_id]
            if expected_revision is not None:
                payload.append(expected_revision)
            fingerprint, prior = self._operation_start(
                stored, operation_id, browser, "disconnect", payload
            )
            if prior is not None:
                return prior
            if registered:
                assert selection_store is not None and expected_revision is not None
                if self._settings is None or self._revalidate is None:
                    raise _fail("not_configured", "Transactional Gemini disconnect is unavailable.")
                recovery_store = self._settings()
                if (
                    not selection_store.explicit_only
                    or selection_store._path != recovery_store._path
                    or selection_store.identity() != recovery_store.identity()
                ):
                    raise _fail(
                        "storage_unavailable", "Provider selection storage is inconsistent."
                    )
                revision_fence = selection_store.disconnect_revision_fence(
                    self._owner_subject, expected_revision
                )
            else:
                revision_fence = nullcontext(True)
            # Writer ordering matches transactional selection: vault, role, settings.
            # A reauthorization of the same grant increments the inventory revision.
            with (
                commit_fence() if commit_fence is not None else nullcontext(),
                revision_fence as current,
            ):
                if not current:
                    return self._operation_finish(
                        stored,
                        operation_id,
                        browser,
                        fingerprint,
                        error_code="stale_revision",
                        live_fenced=registered,
                    )
                connection = stored["connections"].pop(connection_id, None)
                if not connection:
                    receipt = self._operation_finish(
                        stored,
                        operation_id,
                        browser,
                        fingerprint,
                        error_code="connection_unknown",
                        live_fenced=registered,
                    )
                    if registered:
                        return receipt
                    raise _fail("connection_unknown", "Gemini connection is unavailable.")
                subject = connection["subject"]
                if not any(item["subject"] == subject for item in stored["connections"].values()):
                    stored["accounts"].pop(subject)
                    pending = stored.get("pending")
                    if pending and pending["account"]["subject"] == subject:
                        stored.pop("pending")
                # Only local grant removal; never revoke a Google account grant.
                return self._operation_finish(
                    stored,
                    operation_id,
                    browser,
                    fingerprint,
                    connection_id=connection_id,
                    live_fenced=registered,
                )

    @contextmanager
    def dispatch_fence(self, expected: GeminiAccess) -> Iterator[GeminiAccess]:
        """Fence a short, durable admission transaction against grant changes.

        The caller must verify the trusted session and reserve/claim the attempt
        inside the fence. No await, network I/O, or credential refresh inside it.
        A separate auth database fence is required for session/role revocation.
        Acquire the vault lock before the admission database transaction.
        """
        if self._revalidate is None or not isinstance(expected, GeminiAccess):
            raise _fail("session_invalid", "A verified Gemini admission is required.")
        with self._locked():
            self._check_live()
            stored = self._read()
            connection = stored["connections"].get(expected.connection_id)
            account = stored["accounts"].get(connection["subject"]) if connection else None
            if (
                not connection
                or not account
                or account.get("invalid")
                or account.get("verification_pending")
                or account["expires_at"] <= time.time()
                or account["expires_at"] != expected.expires_at
                or account["generation"] != expected.credential_generation
                or connection["subject"] != expected.account_subject
                or connection["project_id"] != expected.project_id
                or connection["location"] != expected.location
                or not hmac.compare_digest(account["access_token"], expected.access_token)
            ):
                raise _fail("binding_changed", "Gemini admission binding is no longer current.")
            self._check_live()
            yield expected

    async def access(self, connection_id: str) -> GeminiAccess:
        """No ambient ADC, project substitution, account fallback or model selection."""
        with self._locked():
            stored = self._read()
            connection = stored["connections"].get(connection_id)
            if not connection:
                raise _fail("connection_unknown", "Gemini connection is unavailable.")
            account = stored["accounts"][connection["subject"]]
            token = await self._access_token(stored, account)
            self._check_live()
            return GeminiAccess(
                connection_id=connection_id,
                credential_generation=account["generation"],
                account_subject=connection["subject"],
                project_id=connection["project_id"],
                location=connection["location"],
                access_token=token,
                expires_at=account["expires_at"],
            )


def local_selection_store(auth_root: Path) -> ProviderSettings:
    """Open the existing private registration store for recovery, never create it."""
    directory = auth_root / "provider-registration"
    path = directory / "provider-settings.sqlite3"
    try:
        root = directory.lstat()
        if not stat.S_ISDIR(root.st_mode) or root.st_uid != os.getuid() or root.st_mode & 0o077:
            raise ValueError
        fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError
        finally:
            os.close(fd)
        return ProviderSettings(path, explicit_only=True)
    except (OSError, ValueError, sqlite3.Error):
        raise _fail("storage_unavailable", "Provider selection storage is unavailable.") from None


@asynccontextmanager
async def current_service(browser_binding: str | None = None) -> AsyncIterator[GeminiService]:
    """Production boundary: verified member/admin, no browser-selected owner.

    A dedicated OAuth client and separately mounted 32-byte vault key are
    prerequisites. Local Google-auth and hosted mode use the same grant logic;
    unsigned/guest local mode cannot borrow an operator credential.
    """
    async with service_for_verified_principal(
        cloud_auth.current_principal(), browser_binding=browser_binding
    ) as service:
        yield service


@asynccontextmanager
async def service_for_verified_principal(
    principal: cloud_auth.Principal | None,
    *,
    browser_binding: str | None = None,
) -> AsyncIterator[GeminiService]:
    """Internal adapter seam, callable only with a server-verified principal."""
    cfg = cloud_auth.config()
    if (
        not cfg.enabled
        or cfg.error
        or cfg.database is None
        or not cfg.origin
        or principal is None
        or principal.subject.startswith(("local-admin:", "mock:"))
        or cloud_auth.account_role(principal) not in {"member", "admin"}
    ):
        raise _fail("identity_required", "Sign in to SIGMA before connecting Gemini.")
    client_id = os.environ.get("GOOGLE_GEMINI_OAUTH_CLIENT_ID", "").strip()
    key_name = os.environ.get("SIGMA_GEMINI_VAULT_KEY_FILE", "").strip()
    try:
        client_secret = secret_value("GOOGLE_GEMINI_OAUTH_CLIENT_SECRET")
    except SecretConfigurationError:
        client_secret = None
    client_match = re.fullmatch(r"([0-9]+)-[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", client_id)
    identity_project = (cfg.client_id or "").split("-", 1)[0]
    if (
        not client_match
        or client_match.group(1) == identity_project
        or not client_secret
        or not key_name
        or not Path(key_name).is_absolute()
        or cloud_auth._mock_enabled(cfg)
        or (not cfg.local and os.environ.get("SIGMA_GEMINI_CALLBACK_LOGGING_VERIFIED") != "1")
    ):
        raise _fail(
            "not_configured", "Independent Gemini OAuth and encrypted storage are not configured."
        )
    root = cfg.database.parent / "gemini-vault"
    try:
        root.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        raise _fail("storage_unavailable", "Gemini credential storage is unavailable.") from None
    config = OAuthConfig(client_id, client_secret, cfg.origin + "/api/ai/auth/callback/gemini")
    vault = Vault(root, Path(key_name))
    auth_root = cfg.database.parent

    def settings() -> ProviderSettings:
        return local_selection_store(auth_root)

    def revalidate() -> bool:
        if cloud_auth.account_role(principal) not in {"member", "admin"}:
            return False
        if browser_binding is None:
            return True
        return cloud_auth.resolve_session(browser_binding) == principal

    if not revalidate():
        raise _fail("session_invalid", "The SIGMA session is no longer authorized.")
    async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as client:
        yield GeminiService(
            principal.subject,
            principal.email,
            config,
            vault,
            client,
            revalidate=revalidate,
            settings=settings if cfg.local else None,
        )
