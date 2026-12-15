"""Gemini OAuth HTTP boundary; existing SIGMA identity is never changed."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, contextmanager

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from sigma import cloud_auth, cloud_workspaces
from sigma import gemini_connection as gemini
from sigma.projects import ProjectError
from sigma.provider_settings import PMTSlot

router = APIRouter(tags=["gemini"])
_PREFIX = "/api/ai/gemini"


class Attempt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempt_id: str = Field(min_length=20, max_length=128)


class Pending(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pending_id: str = Field(min_length=20, max_length=128)


class ProjectVerification(Pending):
    project_id: str = Field(max_length=30)
    location: str = Field(max_length=64)


class Selection(ProjectVerification):
    operation_id: str = Field(pattern="^" + gemini._OPERATION_ID.pattern.removesuffix(r"\Z") + "$")


class TransactionalSelection(Selection):
    model_id: str = Field(min_length=1, max_length=128)
    thinking_id: str = Field(min_length=1, max_length=128)
    expected_revision: str = Field(min_length=1, max_length=128)
    slot: PMTSlot = "primary"


class Connection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: str = Field(pattern="^" + gemini._OPERATION_ID.pattern.removesuffix(r"\Z") + "$")
    connection_id: str = Field(min_length=20, max_length=128)
    expected_revision: str | None = Field(default=None, min_length=1, max_length=128)


class Cancellation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempt_id: str | None = Field(default=None, min_length=20, max_length=128)
    pending_id: str | None = Field(default=None, min_length=20, max_length=128)


def _cookie(state: str, cfg: cloud_auth.Config) -> str:
    prefix = "sigma-gemini-" if cfg.local else "__Host-sigma-gemini-"
    return prefix + gemini._digest(state)[:32]


def _browser(request: Request) -> str:
    cfg = cloud_auth.config()
    raw = cloud_auth._raw_session(request, cfg)
    if not raw:
        raise HTTPException(401, "A verified SIGMA browser session is required.")
    return raw


@asynccontextmanager
async def _service(request: Request) -> AsyncIterator[gemini.GeminiService]:
    cfg = cloud_auth.config()
    if request.method != "GET" and request.headers.get("origin") != cfg.origin:
        raise HTTPException(403, "Request origin is not authorized.")
    binding = _browser(request)
    try:
        async with gemini.current_service(binding) as service:
            yield service
    except gemini.GeminiConnectionError as exc:
        status = {
            "identity_required": 401,
            "not_configured": 503,
            "storage_unavailable": 503,
            "temporary": 503,
            "busy": 409,
            "confirmation_pending": 409,
            "operation_conflict": 409,
            "operation_limit": 409,
            "project_denied": 403,
            "access_denied": 403,
            "connection_unknown": 404,
        }.get(exc.code, 400)
        detail = {"code": exc.code, "message": str(exc)}
        if exc.diagnostic:
            detail["diagnostic"] = exc.diagnostic
        raise HTTPException(status, detail) from None


@router.post(_PREFIX + "/start")
async def start(request: Request, response: Response):
    async with _service(request) as service:
        result = await service.begin(_browser(request))
    if "pending_id" in result:
        response.headers["Cache-Control"] = "no-store"
        return result
    cfg = cloud_auth.config()
    state = result["state"]
    window = cloud_auth._window_id(request) or "default"
    response.set_cookie(
        _cookie(state, cfg),
        state + "." + window,
        httponly=True,
        secure=not cfg.local,
        samesite="lax",
        path="/",
        max_age=gemini._FLOW_SECONDS,
    )
    return {"authorization_url": result["authorization_url"], "attempt_id": state}


@router.post(_PREFIX + "/resume")
async def resume(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    async with _service(request) as service:
        return service.resume(_browser(request))


@router.post(_PREFIX + "/catalog")
async def pending_catalog(request: Request, response: Response, body: ProjectVerification):
    response.headers["Cache-Control"] = "no-store"
    async with _service(request) as service:
        models = await service.pending_catalog(
            body.pending_id, _browser(request), body.project_id, body.location
        )
        return {"project_id": body.project_id, "location": body.location, "models": models}


@router.get("/api/ai/auth/callback/gemini", response_class=HTMLResponse)
async def callback(request: Request, state: str = "", code: str = "", error: str = ""):
    # This path is public in the existing middleware solely to permit the
    # OAuth redirect. Re-authenticate the original window's session ourselves.
    # Uvicorn constructs its access-log request target at response start.
    # FastAPI has already parsed the callback parameters; redact the query.
    request.scope["query_string"] = b""
    cfg = cloud_auth.config()
    response = HTMLResponse(
        "<!doctype html><meta charset=utf-8><title>SIGMA Gemini</title>"
        "<p>Return to SIGMA to continue connecting Gemini. You may close this window.</p>",
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
            "X-Content-Type-Options": "nosniff",
        },
    )
    if not gemini._opaque(state):
        response.status_code = 400
        return response
    name = _cookie(state, cfg)
    cookie = request.cookies.get(name, "")
    cookie_state, separator, window = cookie.partition(".")
    if not separator or (window != "default" and not cloud_auth._WINDOW_ID.fullmatch(window)):
        response.status_code = 400
        return response
    raw = cloud_auth._window_session(request, cfg, None if window == "default" else window)
    try:
        principal = cloud_auth.resolve_session(raw)
        if raw is None or principal is None:
            response.status_code = 401
        else:
            async with gemini.service_for_verified_principal(
                principal, browser_binding=raw
            ) as service:
                await service.finish(raw, state, cookie_state, code=code, error=error)
    except (OSError, RuntimeError):
        # No Google error text, account label, code or token is emitted here.
        response.status_code = 400
    response.delete_cookie(name, path="/", secure=not cfg.local, httponly=True, samesite="lax")
    return response


@router.post(_PREFIX + "/status")
async def status(request: Request, body: Attempt):
    async with _service(request) as service:
        return service.status(_browser(request), body.attempt_id)


@router.post(_PREFIX + "/projects")
async def projects(request: Request, body: Pending):
    async with _service(request) as service:
        return await service.projects(body.pending_id, _browser(request))


@router.post(_PREFIX + "/verify")
async def verify(request: Request, response: Response, body: ProjectVerification):
    response.headers["Cache-Control"] = "no-store"
    async with _service(request) as service:
        validation = await service.verify_pending_project(
            body.pending_id, _browser(request), body.project_id, body.location
        )
    return {"project_id": body.project_id, "location": body.location, "validation": validation}


def _explicit_registration(request: Request):
    from sigma.provider_registration import ProviderRegistration

    registration = getattr(request.app.state, "provider_registration", None)
    if (
        cloud_auth.config().local
        and getattr(request.app.state, "provider_registration_enabled", False) is True
        and isinstance(registration, ProviderRegistration)
        and registration.store.explicit_only
    ):
        return registration
    return None


@router.post(_PREFIX + "/commit-selection")
async def commit_selection(request: Request, response: Response, body: TransactionalSelection):
    from sigma.provider_inventory import _live_policy
    from sigma.provider_lifecycle import BrowserAuthority, role_fence

    response.headers["Cache-Control"] = "no-store"
    registration = _explicit_registration(request)
    if registration is None:
        raise HTTPException(503, "Transactional provider selection is unavailable.")
    async with _service(request) as service:
        binding = _browser(request)
        try:
            authority = BrowserAuthority.verify(binding)
        except ProjectError:
            raise HTTPException(401, "Verified provider session required.") from None

        @contextmanager
        def fence():
            try:
                with role_fence(authority) as live:
                    workspace = cloud_workspaces.current()
                    if (
                        workspace is None
                        or workspace.guest
                        or workspace.verified_subject != authority.owner
                        or workspace.email != live.principal.email
                        or _live_policy(live)[1]
                    ):
                        raise ProjectError("Provider selection is not authorized.")
                    yield
            except ProjectError:
                raise gemini._fail(
                    "access_denied", "Provider selection is not authorized."
                ) from None

        receipt = await service.confirm_selected(
            body.pending_id,
            binding,
            body.project_id,
            body.location,
            operation_id=body.operation_id,
            expected_revision=body.expected_revision,
            commit_fence=fence,
            selection_store=registration.store,
            slot=body.slot,
            model_id=body.model_id,
            thinking_id=body.thinking_id,
        )
    if receipt.get("error_code") == "stale_revision":
        response.status_code = 409
    return receipt


@router.post(_PREFIX + "/confirm")
async def confirm(request: Request, body: Selection):
    if _explicit_registration(request) is not None:
        raise HTTPException(409, "Use the transactional provider selection action.")
    async with _service(request) as service:
        return await service.confirm(
            body.pending_id,
            _browser(request),
            body.project_id,
            body.location,
            operation_id=body.operation_id,
        )


@router.post(_PREFIX + "/cancel")
async def cancel(request: Request, response: Response, body: Cancellation):
    if bool(body.attempt_id) == bool(body.pending_id):
        raise HTTPException(400, "Specify exactly one Gemini authorization attempt or selection.")
    async with _service(request) as service:
        binding = _browser(request)
        if body.pending_id:
            return await service.cancel(body.pending_id, binding)
        assert body.attempt_id is not None
        cfg = cloud_auth.config()
        name = _cookie(body.attempt_id, cfg)
        result = await service.cancel_attempt(binding, body.attempt_id)
        response.delete_cookie(name, path="/", secure=not cfg.local, httponly=True, samesite="lax")
        return result


@router.post(_PREFIX + "/disconnect")
async def disconnect(request: Request, response: Response, body: Connection):
    from sigma.provider_lifecycle import BrowserAuthority, role_fence

    response.headers["Cache-Control"] = "no-store"
    registration = _explicit_registration(request)
    async with _service(request) as service:
        binding = _browser(request)
        if registration is None:
            if body.expected_revision is not None:
                raise HTTPException(409, "Transactional Gemini disconnect is unavailable.")
            return await service.disconnect(
                body.connection_id, binding, operation_id=body.operation_id
            )
        if body.expected_revision is None:
            raise HTTPException(422, "Current provider inventory revision is required.")
        try:
            authority = BrowserAuthority.verify(binding)
        except ProjectError:
            raise HTTPException(401, "Verified provider session required.") from None

        @contextmanager
        def fence():
            try:
                with role_fence(authority) as live:
                    workspace = cloud_workspaces.current()
                    if (
                        workspace is None
                        or workspace.guest
                        or workspace.verified_subject != authority.owner
                        or workspace.email != live.principal.email
                    ):
                        raise ProjectError("Gemini disconnect is not authorized.")
                    yield
            except ProjectError:
                raise gemini._fail(
                    "access_denied", "Gemini disconnect is not authorized."
                ) from None

        receipt = await service.disconnect(
            body.connection_id,
            binding,
            operation_id=body.operation_id,
            expected_revision=body.expected_revision,
            selection_store=registration.store,
            commit_fence=fence,
        )
    if receipt.get("error_code") == "stale_revision":
        response.status_code = 409
    elif receipt.get("error_code") == "connection_unknown":
        response.status_code = 404
    return receipt


@router.get(_PREFIX + "/operations/{operation_id}")
async def operation(request: Request, response: Response, operation_id: str):
    response.headers["Cache-Control"] = "no-store"
    async with _service(request) as service:
        return service.operation(operation_id, _browser(request))


@router.get(_PREFIX + "/connections")
async def connections(request: Request):
    async with _service(request) as service:
        return {"connections": service.connections()}
