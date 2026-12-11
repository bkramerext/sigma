"""Private model RPC for SIGMA's shared, user-isolated Personal worker.

Runs locally and hosted. The worker uses per-workspace HMACs and retains all
provider credentials privately; no OAuth code or token crosses the frontend.
Legacy synthetic providers are available only in explicit CI test mode.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import sqlite3
import stat
import time
from typing import Any

import httpx
import synthetic_signin

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from sigma import ai_store, chatgpt_auth, openai_connection, plan_stream
from sigma.inference_adapter import _assert_credential_absent
from sigma.model_catalog import CATALOG
from sigma.projects import ProjectError

if not (
    os.environ.get("SIGMA_AUTH_POC_LAB") == "1"
    or (
        os.environ.get("SIGMA_PERSONAL_SHARED_VAULT") == "1"
        and os.environ.get("SIGMA_PERSONAL_SHARED_REAL_SIGNIN") == "1"
    )
):
    raise RuntimeError("Private Personal model worker is not enabled")

MAX_RPC_BYTES = 1_000_000

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)


def _provider_body(payload: dict[str, Any]) -> bytes:
    """Use the same compact UTF-8 bytes for the size check and upstream body."""
    return json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


class ModelRequest(BaseModel):
    """Strict bound request: no provider URL, bearer token, or arbitrary headers."""

    model_config = ConfigDict(extra="forbid", strict=True)

    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    expected_binding: str = Field(pattern=r"^[0-9a-f]{64}$")
    payload: dict[str, Any]
    timeout_seconds: int = Field(default=60, ge=1, le=3600)

    @model_validator(mode="after")
    def bounded(self) -> ModelRequest:
        body = self.payload
        if (
            not isinstance(body.get("model"), str)
            or body.get("store") is not False
            or body.get("stream") is not True
            or body.keys() - {
                "model", "store", "stream", "input", "instructions", "reasoning", "text",
                "max_output_tokens",
            }
            or (
                "max_output_tokens" in body
                and (type(body["max_output_tokens"]) is not int or body["max_output_tokens"] <= 0)
            )
            or "input" not in body
            or len(_provider_body(body)) > MAX_RPC_BYTES
        ):
            raise ValueError("Unsafe model request")
        return self


_catalog_lock = asyncio.Lock()
_catalog_cache: tuple[bytes, float, list[str]] | None = None


def _valid_rpc_key(request: Request) -> bool:
    if os.environ.get("SIGMA_PERSONAL_SHARED_VAULT") == "1":
        # The backend derives workspace identity from the verified Google
        # subject. The shared service authenticates the exact same workspace
        # on EVERY RPC; one user's token cannot address another user's vault.
        workspace = request.headers.get("x-sigma-workspace", "")
        key = request.headers.get("x-sigma-worker-key", "")
        seed = os.environ.get("SIGMA_AUTH_POC_RPC_SEED", "")
        if (
            not re.fullmatch(r"[0-9a-f]{32}", workspace)
            or not re.fullmatch(r"[0-9a-f]{64}", key)
            or not re.fullmatch(r"[0-9a-f]{64}", seed)
        ):
            return False
        expected = hmac.digest(bytes.fromhex(seed), workspace.encode("ascii"), "sha256")
        return hmac.compare_digest(bytes.fromhex(key), expected)
    key = os.environ.get("SIGMA_AUTH_POC_RPC_KEY", "")
    return (
        os.environ.get("SIGMA_AUTH_POC_LOCAL_DOCKER") == "1"
        and os.environ.get("SIGMA_AUTH_POC_REAL_SIGNIN") == "1"
        and re.fullmatch(r"[0-9a-f]{64}", key) is not None
        and hmac.compare_digest(key.encode(), request.headers.get("x-sigma-worker-key", "").encode())
    )


async def _verified_account() -> tuple[dict[str, Any], str | None]:
    global _catalog_cache
    session = await chatgpt_auth.session()
    account = session.get("account")
    if (
        session.get("mode") != "chatgpt"
        or session.get("status") != "connected"
        or not isinstance(account, dict)
        or account.get("plan_authorized") is not True
        or not isinstance(account.get("access_token"), str)
        or not account["access_token"]
        or not isinstance(session.get("account_id"), str)
    ):
        return {"status": "disconnected", "binding": None, "models": [], "account_label": None}, None

    token = account["access_token"]
    token_digest = hashlib.sha256(token.encode()).digest()
    async with _catalog_lock:
        cached = _catalog_cache
        if cached is None or cached[0] != token_digest or cached[1] <= time.monotonic():
            catalog = await openai_connection._check(token, "chatgpt")
            models = [model for model in catalog.order if model in CATALOG]
            if catalog.result["status"] != "connected" or not models:
                return {"status": "unavailable", "binding": None, "models": [], "account_label": None}, None
            _catalog_cache = (token_digest, time.monotonic() + openai_connection.TTL, models)
        else:
            models = cached[2]
    binding = hashlib.sha256(session["account_id"].encode()).hexdigest()
    return {
        "status": "verified", "binding": binding, "models": models,
        "account_label": (account.get("email") or account.get("name") or "ChatGPT account")[:254],
    }, token


def _claim_rpc(request_id: str) -> None:
    """Consume a worker request ID durably, while the credential mutex is held.

    Store only opaque random IDs, not payloads, account identifiers or secrets.
    Never age out an ambiguous attempt or replay a previously consumed ID.
    The private workspace volume persists across worker restarts.
    """
    path = ai_store.directory() / "model-attempts.sqlite"
    if not re.fullmatch(r"[0-9a-f]{32}", request_id):
        raise HTTPException(422, "Invalid Personal request identity.")
    try:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise OSError("Unsafe attempt ledger")
        finally:
            os.close(fd)
        db = sqlite3.connect(path, timeout=0)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("CREATE TABLE IF NOT EXISTS attempts (id BLOB PRIMARY KEY) WITHOUT ROWID")
            with db:
                db.execute("INSERT INTO attempts VALUES (?)", (bytes.fromhex(request_id),))
        finally:
            db.close()
        directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, "Personal request was already dispatched or reserved.") from exc
    except (OSError, sqlite3.Error) as exc:
        raise HTTPException(503, "Personal request authorization storage is unavailable.") from exc


async def _authorize_dispatch(expected_binding: str, token: str, request_id: str) -> None:
    """Linearize worker authorization against the actual credential-store mutex.

    Catalog discovery may refresh credentials or await the provider, so recheck
    the exact snapshot under the same cross-process lock as revoke/rebind.
    No provider I/O while holding this lock. A later revoke cannot retract an
    already authorized dispatch; the backend retains its durable attempt claim.
    """
    async with ai_store.transaction() as state:
        identifier = state.get("active")
        account = state["accounts"].get(identifier)
        expiry = account.get("expires_at") if isinstance(account, dict) else None
        if (
            state.get("mode") != "chatgpt"
            or not isinstance(identifier, str)
            or hashlib.sha256(identifier.encode()).hexdigest() != expected_binding
            or not isinstance(account, dict)
            or account.get("plan_authorized") is not True
            or not chatgpt_auth.PLAN_SCOPES.issubset(account.get("scopes", []))
            or not isinstance(account.get("access_token"), str)
            or not hmac.compare_digest(account["access_token"].encode(), token.encode())
            or type(expiry) not in (int, float)
            or not time.time() < expiry < float("inf")
        ):
            raise HTTPException(409, "The selected ChatGPT account or credential changed.")
        _claim_rpc(request_id)


@app.get("/v1/account")
async def account_status(request: Request) -> dict[str, Any]:
    if not _valid_rpc_key(request):
        # The broker also uses this endpoint as a credential-free health probe.
        return {"status": "disabled", "binding": None, "models": [], "account_label": None}
    try:
        snapshot, _ = await _verified_account()
        return snapshot
    except (ProjectError, OSError, ValueError, KeyError, TypeError) as exc:
        raise HTTPException(503, "Could not check the isolated ChatGPT account.") from exc


@app.get("/v1/test-account")
async def test_account_status(request: Request) -> dict[str, bool]:
    if not _valid_rpc_key(request):
        raise HTTPException(403, "Personal ChatGPT test status denied.")
    if os.environ.get("SIGMA_PERSONAL_SHARED_VAULT") == "1":
        # Synthetic sign-in isn't part of the shared real-account service.
        return {"verified": False}
    if not synthetic_signin.enabled():
        raise HTTPException(404)
    return {"verified": synthetic_signin.verified()}


@app.get("/v1/preview-state")
async def preview_state(request: Request) -> dict[str, str]:
    if not _valid_rpc_key(request):
        raise HTTPException(403, "Personal ChatGPT preview access denied.")
    if (
        os.environ.get("SIGMA_PERSONAL_SHARED_VAULT") == "1"
        and not getattr(request.state, "shared_browser_active", False)
    ):
        # An idle or foreign workspace must never see the active user's
        # OAuth progress, even though the account RPC itself is authenticated.
        return {"phase": "unavailable"}
    shared_real = (
        os.environ.get("SIGMA_PERSONAL_SHARED_VAULT") == "1"
        and os.environ.get("SIGMA_PERSONAL_SHARED_REAL_SIGNIN") == "1"
    )
    legacy_local = (
        os.environ.get("SIGMA_PERSONAL_SHARED_VAULT") != "1"
        and os.environ.get("SIGMA_AUTH_POC_LAB") == "1"
        and os.environ.get("SIGMA_AUTH_POC_LOCAL_DOCKER") == "1"
        and os.environ.get("SIGMA_AUTH_POC_REAL_SIGNIN") == "1"
    )
    if not (shared_real or legacy_local):
        raise HTTPException(404)
    try:
        async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
            result = await client.get("http://127.0.0.1:8001/preview-state")
            result.raise_for_status()
            phase = result.json()["phase"]
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise HTTPException(503, "The worker could not report sign-in progress.") from exc
    return {"phase": phase}


@app.post("/v1/disconnect")
async def disconnect(request: Request) -> dict[str, bool]:
    if not _valid_rpc_key(request):
        raise HTTPException(403, "Personal ChatGPT disconnect is unavailable.")
    if os.environ.get("SIGMA_PERSONAL_SHARED_VAULT") == "1":
        # Shared service already binds the verified workspace context in its
        # middleware. Calling legacy /disconnect would instead use whichever
        # browser is currently active, violating user isolation.
        try:
            await chatgpt_auth.disconnect()
        except ProjectError as exc:
            raise HTTPException(503, "Could not disconnect ChatGPT account.") from exc
        return {"disconnected": True}
    try:
        async with httpx.AsyncClient(timeout=45, trust_env=False) as client:
            result = await client.post(
                "http://127.0.0.1:8001/disconnect",
                headers={"X-Sigma-Worker-Key": request.headers["x-sigma-worker-key"]},
            )
            result.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(503, "Could not disconnect the isolated ChatGPT account.") from exc
    return {"disconnected": True}


@app.post("/v1/response")
async def response(request: Request) -> dict[str, Any]:
    if not _valid_rpc_key(request):
        raise HTTPException(403, "Personal ChatGPT provider requests are not enabled.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_RPC_BYTES:
            raise HTTPException(413, "Worker request is too large.")
        raw.extend(chunk)
    try:
        body = ModelRequest.model_validate_json(bytes(raw))
    except ValidationError as exc:
        raise HTTPException(422, "Invalid Personal ChatGPT request.") from exc

    try:
        async with asyncio.timeout(body.timeout_seconds):
            account, token = await _verified_account()
            model = body.payload["model"]
            if (
                not token
                or account["binding"] != body.expected_binding
                or model not in account["models"]
            ):
                raise HTTPException(409, "The selected ChatGPT account or model changed.")
            wire = _provider_body(body.payload)
            _assert_credential_absent(wire, token)
            await _authorize_dispatch(body.expected_binding, token, body.request_id)
            bounded = "max_output_tokens" in body.payload
            async with (
                httpx.AsyncClient(
                    timeout=max(1, body.timeout_seconds - 5),
                    trust_env=False,
                    follow_redirects=False,
                ) as client,
                client.stream(
                    "POST",
                    "https://api.openai.com/v1/responses",
                    headers={
                        "Authorization": "Bearer " + token,
                        "Accept": "text/event-stream",
                        "Content-Type": "application/json",
                        **({"Accept-Encoding": "identity"} if bounded else {}),
                    },
                    content=wire,
                ) as upstream,
            ):
                if upstream.status_code != 200:
                    raise HTTPException(502, f"ChatGPT rejected this request (HTTP {upstream.status_code}).")
                encoding = upstream.headers.get("content-encoding", "identity")
                if bounded and encoding.strip().lower() != "identity":
                    raise HTTPException(502, "Unexpected ChatGPT response encoding.")
                result = await plan_stream.completed(
                    upstream,
                    max_stream_bytes=16_000_000,
                    max_event_chars=4_000_000,
                    max_events=100_000,
                    max_text_bytes=1_000_000,
                    return_incomplete=bounded,
                )
            incomplete = (
                bounded
                and result.get("status") == "incomplete"
                and isinstance(result.get("incomplete_details"), dict)
                and result["incomplete_details"].get("reason") == "max_output_tokens"
            )
            if (
                result.get("model") != model
                or (result.get("status") != "completed" and not incomplete)
            ):
                raise HTTPException(502, "ChatGPT did not complete the requested model response.")
            return {
                "binding": body.expected_binding,
                "response": {
                    key: result[key]
                    for key in ("id", "status", "model", "output", "usage", "incomplete_details")
                    if key in result
                },
            }
    except (ProjectError, OSError, ValueError, KeyError, TypeError, httpx.HTTPError, TimeoutError) as exc:
        raise HTTPException(502, "The Personal ChatGPT request did not complete.") from exc
