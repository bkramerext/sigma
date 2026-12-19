"""Documented OSS SIWC: discovery, PKCE/OIDC, loopback, refresh and revocation."""

import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt

from sigma.ai_store import directory, sponsor_directory, transaction, transaction_at
from sigma.projects import ProjectError
from sigma.sponsor_diagnostics import record

CALLBACK_HEADER_LIMIT = 65536

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPES = {"resource.invoke", "chatgpt.tokens.use.direct"}
USAGE_URL = "https://chatgpt.com/settings/usage"
EXPECTED_ENDPOINTS = {
    "issuer": ISSUER,
    "authorization_endpoint": ISSUER + "/api/accounts/authorize",
    "token_endpoint": ISSUER + "/api/accounts/oauth/token",
    "revocation_endpoint": ISSUER + "/api/accounts/oauth/revoke",
    "jwks_uri": ISSUER + "/.well-known/jwks.json",
}
TERMINAL_REFRESH = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
}


class AuthFailure(Exception):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


async def http(method: str, url: str, data: dict | None = None) -> tuple[int, dict]:
    # Only fixed trusted endpoints; credentials never traverse redirects/proxies.
    async with (
        asyncio.timeout(10),
        httpx.AsyncClient(timeout=8, trust_env=False, follow_redirects=False) as client,
        client.stream(method, url, data=data) as response,
    ):
        raw = bytearray()
        async for chunk in response.aiter_bytes():
            raw.extend(chunk)
            if len(raw) > 1000000:
                raise ValueError()
        value = json.loads(raw) if raw else {}
        if not isinstance(value, dict):
            raise TypeError()
        return response.status_code, value


async def discovery() -> dict:
    code, value = await http("GET", ISSUER + "/.well-known/openid-configuration")
    if code != 200 or any(
        value.get(key) != expected for key, expected in EXPECTED_ENDPOINTS.items()
    ):
        raise AuthFailure(
            "unavailable",
            "OpenAI sign-in discovery is unavailable or changed. Retry later; no credentials were replaced.",
        )
    return value


async def verify_id(token: str, client_id: str, nonce: str | None) -> dict:
    header = jwt.get_unverified_header(token)
    if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
        raise ValueError()
    code, jwks = await http("GET", EXPECTED_ENDPOINTS["jwks_uri"])
    keys = jwks.get("keys")
    if code != 200 or not isinstance(keys, list) or len(keys) > 32:
        raise ValueError()
    matching = [
        key
        for key in keys
        if key.get("kid") == header["kid"]
        and key.get("kty") == "RSA"
        and key.get("use", "sig") == "sig"
    ]
    if len(matching) != 1:
        raise ValueError()
    key = jwt.PyJWK.from_dict(matching[0], algorithm="RS256")
    claims = jwt.decode(
        token,
        key.key,
        algorithms=["RS256"],
        audience=client_id,
        issuer=ISSUER,
        options={"require": ["sub", "iss", "aud", "exp", "iat"]},
    )
    if (
        not isinstance(claims["sub"], str)
        or not claims["sub"]
        or (
            nonce is not None
            and (
                not isinstance(claims.get("nonce"), str)
                or not hmac.compare_digest(claims["nonce"], nonce)
            )
        )
        or (
            isinstance(claims["aud"], list)
            and len(claims["aud"]) > 1
            and claims.get("azp") != client_id
        )
    ):
        raise ValueError()
    return claims


def timestamp(value: Any) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        return datetime.fromisoformat(value).timestamp()
    raise ValueError()


async def validate_tokens(
    raw: dict, client_id: str, nonce: str | None, previous: dict | None, host: str
) -> dict:
    if raw.get("token_type", "").lower() != "bearer":
        raise ValueError()
    for key in ("access_token", "refresh_token", "id_token"):
        if not isinstance(raw.get(key), str) or not 1 <= len(raw[key]) <= 32000:
            raise ValueError()
    expiry = raw.get("expires_in")
    if not isinstance(expiry, int) or isinstance(expiry, bool) or not 0 < expiry <= 86400:
        raise ValueError()
    if not isinstance(raw.get("scope"), str) or len(raw["scope"]) > 4000:
        raise ValueError()
    if "openid" not in raw["scope"].split():
        raise ValueError()
    claims = await verify_id(raw["id_token"], client_id, nonce)
    if previous and (claims["sub"] != previous["subject"] or client_id != previous["client_id"]):
        raise ValueError()
    now = time.time()
    earliest = (
        timestamp(raw["earliest_refresh_at"]) if raw.get("earliest_refresh_at") is not None else now
    )
    if not 0 <= earliest <= now + 86400:
        raise ValueError()
    return {
        "issuer": ISSUER,
        "subject": claims["sub"],
        "client_id": client_id,
        "email": str(claims.get("email", ""))[:200] if claims.get("email_verified") is True else "",
        "name": str(claims.get("name", "ChatGPT account"))[:100],
        "ext_agent_host_id": host,
        **{
            key: raw[key]
            for key in ("access_token", "refresh_token", "id_token", "token_type", "expires_in")
        },
        "scopes": raw["scope"].split(),
        "expires_at": now + expiry,
        "earliest_refresh_at": earliest,
        "saved_at": datetime.now(UTC).isoformat(),
    }


@dataclass
class Attempt:
    id: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    state: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    nonce: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    verifier: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    account_id: str | None = None
    sponsor: bool = False
    staged_generation: str | None = None
    staged_baseline: str | None = None
    staged_record: dict | None = field(default=None, repr=False)
    hosted: bool = False
    store_directory: Path | None = None
    owner_subject: str | None = None
    client_id: str = "dynamic_agent_client"
    redirect_uri: str = ""
    status: str = "connecting"
    message: str = "Complete sign-in in your browser."
    diagnostic_code: str | None = None
    expires: float = field(default_factory=lambda: time.monotonic() + 300)
    server: asyncio.Server | None = None
    retry_client_id: str | None = None
    consumed: bool = False
    task: asyncio.Task | None = None
    timer: asyncio.TimerHandle | None = None


_attempts: dict[str, Attempt] = {}


def _owner_subject() -> str | None:
    from sigma import cloud_auth

    principal = cloud_auth.current_principal()
    return principal.subject if principal is not None else None


def _attempt_store_directory(sponsor: bool) -> Path:
    return sponsor_directory() if sponsor else directory()


def _owned_attempt(identifier: str, *, staged_generation: str | None = None) -> Attempt:
    attempt = _attempts.get(identifier)
    if attempt is None:
        raise ProjectError("Sign-in attempt expired or belongs to another user.")
    if (
        attempt.staged_generation != staged_generation
        or attempt.owner_subject != _owner_subject()
        or attempt.store_directory is None
        or attempt.store_directory.resolve() != _attempt_store_directory(attempt.sponsor).resolve()
    ):
        raise ProjectError("Sign-in attempt expired or belongs to another user.")
    return attempt


def _cancel_attempt(attempt: Attempt) -> None:
    if attempt.status not in {"connecting", "account_selection"}:
        return
    attempt.staged_record = None
    if attempt.task and not attempt.task.done():
        attempt.task.cancel()
    finish(
        attempt,
        "cancelled",
        "Sign-in cancelled. Your existing account and research were retained.",
    )


def finish(
    attempt: Attempt, status: str, message: str, *, diagnostic_code: str | None = None
) -> None:
    attempt.status, attempt.message = status, message
    attempt.diagnostic_code = diagnostic_code
    if status != "account_selection":
        attempt.staged_record = None
    if attempt.sponsor:
        record("sponsor_oauth", status)
    _urls.pop(attempt.id, None)
    if attempt.server:
        attempt.server.close()
    if attempt.timer and status != "account_selection":
        attempt.timer.cancel()
    # Erase transient proof secrets after the exchange/cancellation.
    attempt.verifier = attempt.nonce = attempt.state = ""


async def begin(
    account_id: str | None = None,
    enable_plan: bool = False,
    retry_attempt_id: str | None = None,
    *,
    sponsor: bool = False,
    staged_generation: str | None = None,
) -> dict:
    if staged_generation is not None and (
        sponsor or account_id is not None or retry_attempt_id is not None
    ):
        raise ProjectError("Staged Personal authorization requires a new grant.")
    for key, attempt in list(_attempts.items()):
        if time.monotonic() > attempt.expires + 60:
            _attempts.pop(key)
    if sum(a.status in {"connecting", "account_selection"} for a in _attempts.values()) >= 4:
        raise ProjectError(
            "A sign-in is already pending. Complete or cancel it before another attempt."
        )
    try:
        endpoints = await discovery()
        from sigma import cloud_workspaces

        attempt = Attempt(
            account_id=account_id,
            sponsor=sponsor,
            staged_generation=staged_generation,
            hosted=cloud_workspaces.enabled(),
            store_directory=_attempt_store_directory(sponsor),
            owner_subject=_owner_subject(),
        )
        attempt_store = attempt.store_directory
        if attempt_store is None:
            raise ProjectError("Personal ChatGPT storage is unavailable.")
        if retry_attempt_id:
            failed = _attempts.get(retry_attempt_id)
            failed_store = failed.store_directory if failed else None
            if (
                not failed
                or failed.owner_subject != attempt.owner_subject
                or failed_store is None
                or failed_store.resolve() != attempt_store.resolve()
                or failed.sponsor != attempt.sponsor
                or failed.account_id != account_id
                or not failed.retry_client_id
                or failed.status != "failed"
                or time.monotonic() > failed.expires
            ):
                raise ProjectError(
                    "Previous sign-in can no longer be retried. Start a new sign-in."
                )
            attempt.client_id = failed.retry_client_id
        async with transaction_at(attempt_store) as state:
            previous = state["accounts"].get(account_id) if account_id else None
            if account_id and not previous:
                raise ProjectError("Saved account was not found. Choose Connect another account.")
            if previous:
                attempt.client_id = previous["client_id"]
            host = state["ext_agent_host_id"]
            if staged_generation is not None:
                from sigma.personal_staged_auth import personal_credential_baseline

                attempt.staged_baseline = personal_credential_baseline(state)
        attempt.server = await asyncio.start_server(
            lambda reader, writer: callback(attempt, reader, writer),
            "127.0.0.1",
            0,
            limit=CALLBACK_HEADER_LIMIT,
        )
        port = attempt.server.sockets[0].getsockname()[1]
        if attempt.hosted:
            from sigma.cloud_auth import config

            origin = config().origin
            if (
                not origin
                or urlsplit(origin).scheme != "https"
                or urlsplit(origin).path not in ("", "/")
            ):
                raise ProjectError(
                    "Hosted ChatGPT callback requires a configured HTTPS public origin."
                )
            attempt.redirect_uri = origin.rstrip("/") + "/api/ai/auth/callback/" + attempt.id
        else:
            attempt.redirect_uri = f"http://127.0.0.1:{port}/auth/callback"
        _attempts[attempt.id] = attempt
        attempt.timer = asyncio.get_running_loop().call_later(
            300,
            finish,
            attempt,
            "cancelled",
            "Sign-in expired. Retry when ready; existing accounts were retained.",
        )
        params = {
            "client_id": attempt.client_id,
            "ext_agent_host_id": host,
            "response_type": "code",
            "redirect_uri": attempt.redirect_uri,
            "scope": SCOPES,
            "resource": RESOURCE,
            "state": attempt.state,
            "nonce": attempt.nonce,
            "code_challenge_method": "S256",
            "code_challenge": base64.urlsafe_b64encode(
                hashlib.sha256(attempt.verifier.encode()).digest()
            )
            .rstrip(b"=")
            .decode(),
        }
        if previous:
            # Hints stay on the backend; authorization URL is handed off via a local
            # no-store redirect so retained ID tokens never appear in React payloads.
            if previous.get("id_token"):
                params["id_token_hint"] = previous["id_token"]
            if previous.get("email"):
                params["login_hint"] = previous["email"]
        elif attempt.client_id == "dynamic_agent_client":
            params["agent_name_hint"] = "SIGMA"
        if enable_plan:
            params["prompt"] = "consent"
        _urls[attempt.id] = endpoints["authorization_endpoint"] + "?" + urlencode(params)
        if sponsor:
            record("sponsor_oauth", "started")
        return {
            "id": attempt.id,
            "status": attempt.status,
            "authorization_url": "/api/ai/auth/open/" + attempt.id,
        }
    except (httpx.HTTPError, TimeoutError, ValueError, jwt.PyJWTError, AuthFailure):
        raise ProjectError(
            "Cannot start ChatGPT sign-in. OpenAI discovery/network validation failed; retry later."
        ) from None


_urls: dict[str, str] = {}


def attempt_status(identifier: str) -> dict:
    attempt = _owned_attempt(identifier)
    if attempt.status in {"connecting", "account_selection"} and time.monotonic() > attempt.expires:
        _cancel_attempt(attempt)
    return {
        "id": attempt.id,
        "status": attempt.status,
        "message": attempt.message,
        "retryable": bool(attempt.retry_client_id),
    }


def cancel(identifier: str, *, staged_generation: str | None = None) -> None:
    attempt = _owned_attempt(identifier, staged_generation=staged_generation)
    _cancel_attempt(attempt)
    _urls.pop(identifier, None)


def authorization_url(identifier: str, *, staged_generation: str | None = None) -> str:
    attempt = _owned_attempt(identifier, staged_generation=staged_generation)
    if attempt.status != "connecting" or attempt.consumed:
        raise ProjectError("Sign-in attempt is no longer active. Retry sign-in.")
    url = _urls.pop(identifier, None)
    if url is None:
        raise ProjectError(
            "The sign-in browser was already opened. Complete it or cancel and retry."
        )
    return url  # Browser handoff can be opened once only.


async def callback(
    attempt: Attempt, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    accepted = False
    rejection = "callback_request"
    failure_code = "callback_invalid"
    try:
        async with asyncio.timeout(20):
            try:
                head = await reader.readuntil(b"\r\n\r\n")
            except asyncio.LimitOverrunError:
                rejection = "callback_headers_too_large"
                raise
            if len(head) > CALLBACK_HEADER_LIMIT:
                rejection = "callback_headers_too_large"
                raise ValueError()
            lines = head[:-4].split(b"\r\n")
            rejection = "callback_request_line"
            method, target, version = lines[0].decode("ascii").split(" ")
            if version not in {"HTTP/1.0", "HTTP/1.1"}:
                raise ValueError()
            parsed = urlsplit(target)
            rejection = "callback_headers"
            headers = {}
            for line in lines[1:]:
                key, value = line.split(b":", 1)
                if not re.fullmatch(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+", key):
                    raise ValueError()
                if any(byte < 32 and byte != 9 or byte == 127 for byte in value):
                    raise ValueError()
                name = key.decode("ascii").lower()
                # Browser cookies and other unused headers can legally contain
                # non-ASCII octets or repeat. Never combine trusted fields.
                if name in {"host", "origin"}:
                    if name in headers:
                        raise ValueError()
                    headers[name] = value.decode("ascii").strip(" \t")
            rejection = "callback_method"
            if method != "GET":
                raise ValueError()
            rejection = "callback_address"
            if (
                parsed.path
                != ("/api/ai/auth/callback/" + attempt.id if attempt.hosted else "/auth/callback")
                or parsed.netloc
                or parsed.scheme
                or headers.get("host") != urlsplit(attempt.redirect_uri).netloc
            ):
                raise ValueError()
            rejection = "callback_origin"
            if headers.get("origin") not in (None, ISSUER):
                raise ValueError()
            rejection = "callback_query"
            query = parse_qs(parsed.query, strict_parsing=True)
            rejection = "callback_state"
            if (
                len(query.get("state", [])) != 1
                or not hmac.compare_digest(query["state"][0], attempt.state)
                or not attempt.state
            ):
                raise ValueError()
            rejection = "callback_inactive"
            if (
                attempt.status != "connecting"
                or attempt.consumed
                or time.monotonic() > attempt.expires
            ):
                raise ValueError()
            # No await between single-use check and consumption.
            attempt.consumed = True
            attempt.task = asyncio.current_task()
            accepted = True
            # A valid single-use state lets us report malformed callback parameters
            # as a terminal failure without exchanging a code. Invalid or unrelated
            # states must never cancel the legitimate pending authorization.
            if any(len(values) != 1 for values in query.values()):
                raise ValueError()
            if "error" in query:
                finish(
                    attempt,
                    "declined",
                    "ChatGPT sign-in was declined. Retry sign-in or choose another billing mode.",
                    diagnostic_code=(
                        "organization_policy_denied"
                        if query["error"] == ["3p_delegated_access_policy_denied"]
                        else "provider_declined"
                    ),
                )
            else:
                client_id = query.get("client_id", [attempt.client_id])[0]
                if (
                    not re.fullmatch(r"[a-zA-Z0-9_-]{1,200}", client_id)
                    or client_id == "dynamic_agent_client"
                    or (
                        attempt.client_id != "dynamic_agent_client"
                        and client_id != attempt.client_id
                    )
                ):
                    raise ValueError()
                code = query.get("code", [""])[0]
                if not 1 <= len(code) <= 4000:
                    raise ValueError()
                store = attempt.store_directory or (
                    sponsor_directory() if attempt.sponsor else directory()
                )
                failure_code = "credential_state_changed"
                async with transaction_at(store) as state:
                    previous = (
                        state["accounts"].get(attempt.account_id) if attempt.account_id else None
                    )
                    if attempt.staged_generation is not None:
                        from sigma.personal_staged_auth import personal_credential_baseline

                        if attempt.staged_baseline != personal_credential_baseline(state):
                            raise ValueError("Staged authorization state changed")
                        if any(
                            account["client_id"] == client_id
                            for account in state["accounts"].values()
                        ):
                            failure_code = "existing_grant"
                            raise ValueError("Staged authorization requires an independent grant")
                    failure_code = "code_exchange_failed"
                    result, raw = await http(
                        "POST",
                        EXPECTED_ENDPOINTS["token_endpoint"],
                        {
                            "grant_type": "authorization_code",
                            "client_id": client_id,
                            "code": code,
                            "code_verifier": attempt.verifier,
                            "redirect_uri": attempt.redirect_uri,
                            "resource": RESOURCE,
                        },
                    )
                    if result != 200:
                        if raw.get("error") == "3p_delegated_access_policy_denied":
                            failure_code = "organization_policy_denied"
                        if raw.get("error") == "invalid_grant":
                            attempt.retry_client_id = client_id
                        raise AuthFailure(
                            "failed",
                            "ChatGPT code exchange failed. Retry sign-in; existing credentials were retained.",
                        )
                    failure_code = "token_validation_failed"
                    record = await validate_tokens(
                        raw, client_id, attempt.nonce, previous, state["ext_agent_host_id"]
                    )
                    # Persist the successful OAuth permission contract with
                    # the user-owned registration. It remains evidence of an
                    # established preference if these tokens later expire.
                    record["plan_authorized"] = PLAN_SCOPES.issubset(record["scopes"])
                    if attempt.sponsor:
                        from sigma.cloud_sponsor import expected_email

                        if record["email"].casefold() != expected_email():
                            raise AuthFailure(
                                "failed",
                                "ChatGPT sponsor identity does not match designated administrator.",
                            )
                    # Same issued client must remain bound to its verified subject.
                    existing = next(
                        (
                            (key, value)
                            for key, value in state["accounts"].items()
                            if value["client_id"] == client_id
                        ),
                        None,
                    )
                    if existing and existing[1]["subject"] != record["subject"]:
                        raise ValueError()
                    if attempt.status != "connecting" or (
                        attempt.staged_generation is not None
                        and time.monotonic() >= attempt.expires
                    ):
                        if attempt.staged_generation is not None:
                            finish(attempt, "cancelled", "Sign-in expired or was cancelled.")
                            return
                        raise ValueError()
                    identifier = attempt.account_id or (
                        existing[0] if existing else secrets.token_urlsafe(18)
                    )
                    if attempt.staged_generation is not None:
                        if any(
                            record["refresh_token"] == account.get("refresh_token")
                            or record["access_token"] == account.get("access_token")
                            for account in state["accounts"].values()
                        ):
                            failure_code = "existing_grant"
                            raise ValueError("Staged authorization returned an existing grant")
                        if record["plan_authorized"]:
                            attempt.staged_record = record
                    else:
                        state["accounts"][identifier] = record
                        state["active"], state["mode"] = identifier, "chatgpt"
                permitted = PLAN_SCOPES.issubset(record["scopes"])
                if attempt.staged_generation is not None:
                    if attempt.status != "connecting" or time.monotonic() >= attempt.expires:
                        finish(attempt, "cancelled", "Sign-in expired or was cancelled.")
                        return
                    finish(
                        attempt,
                        "account_selection" if permitted else "plan_not_permitted",
                        "ChatGPT account authorized for selection."
                        if permitted
                        else "ChatGPT plan permission was not granted.",
                    )
                elif (
                    permitted
                    and not attempt.sponsor
                    and not attempt.hosted
                    and attempt.owner_subject
                ):
                    from sigma import cloud_auth

                    cloud_auth.record_personal_authorization(attempt.owner_subject)
                if attempt.staged_generation is None:
                    finish(
                        attempt,
                        "connected" if permitted else "plan_not_permitted",
                        "ChatGPT connected. Return to SIGMA."
                        if permitted
                        else "Signed in; ChatGPT plan permission was not granted. Enable plan use or choose another billing mode.",
                    )
    except asyncio.CancelledError:
        if accepted:
            finish(attempt, "cancelled", "Sign-in cancelled; no new account was activated.")
    except (
        ValueError,
        KeyError,
        TypeError,
        UnicodeError,
        jwt.PyJWTError,
        AuthFailure,
        ProjectError,
        httpx.HTTPError,
        TimeoutError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
    ):
        if accepted:
            finish(
                attempt,
                "failed",
                "ChatGPT sign-in validation failed. Retry; existing accounts were retained.",
                diagnostic_code=failure_code,
            )
    finally:
        # Never reflect code/state/token/provider error or log the request target.
        # Only this authenticated callback's verified result may claim success.
        if accepted and attempt.status in {"connected", "account_selection"}:
            body = (
                b"ChatGPT sign-in verified. Return to SIGMA to continue. "
                b"You can close this sign-in tab."
            )
            response_line = b"HTTP/1.1 200 OK"
        else:
            # Fixed labels only: never echo callback fields or provider messages.
            # Unauthenticated requests must not change the real attempt's state.
            diagnostic = (attempt.diagnostic_code or attempt.status) if accepted else rejection
            explanations = {
                "callback_request": "SIGMA could not read the callback HTTP request.",
                "callback_request_line": "The callback HTTP request line was invalid.",
                "callback_headers": "The callback contained invalid HTTP headers.",
                "callback_headers_too_large": "The callback HTTP headers exceeded the allowed size.",
                "callback_method": "SIGMA received an unexpected callback HTTP method.",
                "callback_address": "The callback address did not match the sign-in request.",
                "callback_origin": "SIGMA rejected the callback's browser origin.",
                "callback_query": "The callback query could not be parsed.",
                "callback_state": "SIGMA could not verify the callback state.",
                "callback_inactive": "The sign-in attempt was no longer active.",
                "callback_invalid": "The authenticated callback parameters were invalid.",
                "organization_policy_denied": "Your organization does not allow this app to use the ChatGPT plan.",
                "provider_declined": "ChatGPT declined the authorization.",
                "credential_state_changed": "The existing credential state changed during sign-in.",
                "existing_grant": "ChatGPT returned a grant already in use by SIGMA.",
                "code_exchange_failed": "SIGMA could not exchange the authorization code.",
                "token_validation_failed": "SIGMA could not validate the returned tokens.",
                "plan_not_permitted": "ChatGPT plan permission was not granted.",
                "cancelled": "The authorization expired or was cancelled.",
            }
            explanation = explanations.get(diagnostic, "The authorization was not completed.")
            body = (
                "ChatGPT sign-in did not complete. "
                + explanation
                + " Return to SIGMA to review the status or cancel sign-in. "
                "You can close this sign-in tab."
            ).encode("utf-8")
            response_line = b"HTTP/1.1 400 Bad Request"
        try:
            writer.write(
                response_line
                + b"\r\nContent-Type: text/plain; charset=utf-8\r\nCache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nContent-Security-Policy: default-src 'none'\r\nConnection: close\r\nContent-Length: "
                + str(len(body)).encode()
                + b"\r\n\r\n"
                + body
            )
            await writer.drain()
        except (OSError, ConnectionError):
            pass
        writer.close()
        if accepted:
            _urls.pop(attempt.id, None)


async def session(account_id: str | None = None) -> dict:
    """Return backend-only credential snapshot, refreshing serially when necessary."""
    async with transaction() as state:
        # An explicitly selected account (the designated sponsor) is independent
        # of the shared UI billing choice made by a local personal connection.
        mode = "chatgpt" if account_id is not None else state["mode"]
        selected_id = account_id if account_id is not None else state["active"]
        account = state["accounts"].get(selected_id)
        if mode != "chatgpt":
            return {"mode": mode, "account": None}
        if not account or not account.get("access_token"):
            return {
                "mode": mode,
                "account": account,
                "status": "reauth_required" if account else "disconnected",
            }
        now = time.time()
        if account["expires_at"] <= now + 60:
            if now < account.get("earliest_refresh_at", 0):
                if account["expires_at"] <= now:
                    return {"mode": mode, "account": account, "status": "unavailable"}
            else:
                try:
                    await discovery()
                    code, raw = await http(
                        "POST",
                        EXPECTED_ENDPOINTS["token_endpoint"],
                        {
                            "grant_type": "refresh_token",
                            "client_id": account["client_id"],
                            "refresh_token": account["refresh_token"],
                            "resource": RESOURCE,
                        },
                    )
                    if code != 200:
                        error = raw.get("error")
                        error = error.get("code") if isinstance(error, dict) else error
                        if error in TERMINAL_REFRESH:
                            for key in ("access_token", "refresh_token", "id_token"):
                                account.pop(key, None)
                            return {"mode": mode, "account": account, "status": "reauth_required"}
                        return {
                            "mode": mode,
                            "account": account,
                            "status": "unavailable",
                            "configuration_error": error == "invalid_client",
                        }
                    refreshed = await validate_tokens(
                        raw, account["client_id"], None, account, state["ext_agent_host_id"]
                    )
                    refreshed["plan_authorized"] = bool(
                        account.get("plan_authorized", PLAN_SCOPES.issubset(account["scopes"]))
                        and PLAN_SCOPES.issubset(refreshed["scopes"])
                    )
                    state["accounts"][selected_id] = account = refreshed
                except (
                    httpx.HTTPError,
                    TimeoutError,
                    ValueError,
                    KeyError,
                    TypeError,
                    jwt.PyJWTError,
                    AuthFailure,
                ):
                    return {"mode": mode, "account": account, "status": "unavailable"}
        status = "connected" if PLAN_SCOPES.issubset(account["scopes"]) else "plan_not_permitted"
        return {
            "mode": mode,
            "account": dict(account),
            "status": status,
            "account_id": selected_id,
        }


async def save_api_key(value: str) -> None:
    """Persist a user's explicitly supplied key in their private account store."""
    api_key = value.strip()
    if not 20 <= len(api_key) <= 1024 or any(character.isspace() for character in api_key):
        raise ProjectError("Enter a valid API key.")
    async with transaction() as state:
        state["api_key"] = api_key
        state["mode"] = "api_key"


async def api_key_token() -> str | None:
    """Return the server-only saved API key to the provider adapter."""
    async with transaction() as state:
        value = state.get("api_key")
        return value if isinstance(value, str) and value else None


async def preferences() -> dict:
    async with transaction() as state:
        return {
            "mode": state["mode"],
            "active_account": state["active"],
            "accounts": [
                {
                    "id": key,
                    "label": (account.get("email") or account.get("name") or "ChatGPT account")
                    + " · "
                    + account["client_id"][-6:],
                }
                for key, account in state["accounts"].items()
            ],
            "welcome_pending": not state["welcome_seen"],
            "usage_url": USAGE_URL,
        }


async def select(mode: str, account_id: str | None = None) -> None:
    if mode not in {"chatgpt", "api_key"}:
        raise ProjectError("Choose ChatGPT plan or API-key billing explicitly.")
    async with transaction() as state:
        if account_id is not None:
            if account_id not in state["accounts"]:
                raise ProjectError("Account was not found.")
            state["active"] = account_id
        state["mode"] = mode


async def welcome_seen() -> None:
    async with transaction() as state:
        state["welcome_seen"] = True


async def disconnect() -> dict:
    """Clear local authorization before attempting bounded remote revocation.

    The caller's Confirm action must not be held hostage by OpenAI discovery or
    revocation, and a transient provider outage must never leave reusable local
    credentials behind. Do not perform network IO inside the credential lock.
    """
    owner_subject = _owner_subject()
    current_store = _attempt_store_directory(sponsor=False).resolve()
    for attempt in list(_attempts.values()):
        if (
            not attempt.sponsor
            and attempt.owner_subject == owner_subject
            and attempt.store_directory is not None
            and attempt.store_directory.resolve() == current_store
        ):
            _cancel_attempt(attempt)
    confirmed = False
    async with transaction() as state:
        had_api_key = bool(state.pop("api_key", None))
        account = state["accounts"].get(state["active"])
        refresh_token = account.get("refresh_token") if account else None
        client_id = account.get("client_id") if account else None
        if account:
            for key in ("access_token", "refresh_token", "id_token"):
                account.pop(key, None)

    # Credential removal is committed even if the remote provider is offline.
    # Never retry indefinitely or keep the credential transaction locked while
    # asking OpenAI to revoke an already-removed renewable session.
    if (
        isinstance(refresh_token, str)
        and refresh_token
        and isinstance(client_id, str)
        and client_id
    ):

        async def revoke() -> bool:
            endpoints = await discovery()
            for delay in (0, 0.2):
                if delay:
                    await asyncio.sleep(delay)
                code, _ = await http(
                    "POST",
                    endpoints["revocation_endpoint"],
                    {
                        "token": refresh_token,
                        "token_type_hint": "refresh_token",
                        "client_id": client_id,
                    },
                )
                if code == 200:
                    return True
                if code < 500:
                    break
            return False

        try:
            confirmed = await asyncio.wait_for(revoke(), timeout=4)
        except (httpx.HTTPError, TimeoutError, ValueError, AuthFailure, ProjectError):
            pass

    return {
        "remote_revocation_confirmed": confirmed,
        "message": "Saved API key removed from SIGMA."
        if had_api_key
        else "Disconnected; renewable session revoked."
        if confirmed
        else "Local tokens cleared. Remote revocation was not confirmed; disconnect SIGMA in ChatGPT Settings → Usage if needed.",
    }


async def hosted_callback(identifier: str, query: str) -> None:
    """Forward a public HTTPS OAuth callback to the existing single-use verifier."""
    attempt = _attempts.get(identifier)
    if not attempt or not attempt.hosted or attempt.status != "connecting":
        raise ProjectError("ChatGPT sign-in attempt is not active.")
    # Only the validated HTTPS route can reach this bridge. The verifier checks
    # the exact Host, callback path, OAuth state, nonce and PKCE code exchange.
    target = "/api/ai/auth/callback/" + identifier
    if query:
        target += "?" + query
    host = urlsplit(attempt.redirect_uri).netloc
    if attempt.server is None:
        raise ProjectError("Sign-in callback listener is unavailable.")
    reader, writer = await asyncio.open_connection(
        "127.0.0.1", attempt.server.sockets[0].getsockname()[1]
    )
    try:
        writer.write(f"GET {target} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode("ascii"))
        await writer.drain()
        await asyncio.wait_for(reader.read(4096), timeout=25)
    finally:
        writer.close()
        await writer.wait_closed()
