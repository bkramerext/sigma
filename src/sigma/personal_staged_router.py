"""Local-only staged Personal OAuth HTTP boundary."""

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from sigma import chatgpt_auth, cloud_auth, personal_browser, personal_staged_auth
from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_settings import PMTSlot

router = APIRouter(prefix="/api/ai/personal/stage", tags=["personal"])


class Attempt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempt_id: str = Field(min_length=20, max_length=128)


class Cancellation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attempt_id: str | None = Field(default=None, min_length=20, max_length=128)
    pending_id: str | None = Field(default=None, min_length=20, max_length=128)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pending_id: str = Field(min_length=20, max_length=128)
    expected_revision: str = Field(min_length=1, max_length=128)
    operation_id: str = Field(min_length=36, max_length=36)
    slot: PMTSlot = "primary"


def authority(request: Request) -> BrowserAuthority:
    cfg = cloud_auth.config()
    if request.method != "GET" and request.headers.get("origin") != cfg.origin:
        raise HTTPException(403, "Request origin is not authorized.")
    if not cfg.local or personal_browser.enabled():
        raise HTTPException(503, "Staged Personal authorization is unavailable for this runtime.")
    registration = getattr(request.app.state, "provider_registration", None)
    if (
        not getattr(request.app.state, "provider_registration_enabled", False)
        or registration is None
        or not registration.store.explicit_only
    ):
        raise HTTPException(503, "Transactional provider selection is unavailable.")
    try:
        verified = BrowserAuthority.verify(cloud_auth._raw_session(request, cfg))
        principal = cloud_auth.current_principal()
        if principal is None or principal.subject != verified.owner:
            raise ProjectError("Verified provider session required.")
        return verified
    except ProjectError:
        raise HTTPException(401, "Verified provider session required.") from None


@router.post("/start")
async def start(request: Request, response: Response):
    verified = authority(request)
    response.headers["Cache-Control"] = "no-store"
    result = await chatgpt_auth.begin(staged_generation=verified.generation)
    return {
        "attempt_id": result["id"],
        "authorization_url": "/api/ai/personal/stage/open/" + result["id"],
    }


@router.get("/open/{identifier}")
async def open_authorization(identifier: str, request: Request):
    verified = authority(request)
    personal_staged_auth.owned_attempt(identifier, verified)
    return RedirectResponse(
        chatgpt_auth.authorization_url(identifier, staged_generation=verified.generation),
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.post("/status")
async def status(body: Attempt, request: Request, response: Response):
    attempt = personal_staged_auth.owned_attempt(body.attempt_id, authority(request))
    response.headers["Cache-Control"] = "no-store"
    if attempt.status == "account_selection" and attempt.staged_record is not None:
        account = attempt.staged_record
        return {
            "status": "account_selection",
            "pending_id": attempt.id,
            "account_label": account.get("email") or account.get("name") or "ChatGPT account",
        }
    return {
        "status": "authorizing" if attempt.status == "connecting" else attempt.status,
        "message": attempt.message,
        **({"diagnostic_code": attempt.diagnostic_code} if attempt.diagnostic_code else {}),
    }


@router.post("/cancel")
async def cancel(body: Cancellation, request: Request):
    if bool(body.attempt_id) == bool(body.pending_id):
        raise HTTPException(400, "Specify one authorization attempt.")
    identifier = body.attempt_id or body.pending_id
    assert identifier is not None
    verified = authority(request)
    personal_staged_auth.owned_attempt(identifier, verified, allow_expired=True)
    chatgpt_auth.cancel(identifier, staged_generation=verified.generation)
    return {"cancelled": True}


@router.post("/commit-selection")
async def commit(body: Selection, request: Request, response: Response):
    verified = authority(request)
    response.headers["Cache-Control"] = "no-store"
    receipt = await personal_staged_auth.commit(
        verified,
        request.app.state.provider_registration.store,
        body.pending_id,
        body.expected_revision,
        body.operation_id,
        slot=body.slot,
    )
    if receipt.get("error_code") == "stale_revision":
        response.status_code = 409
    return receipt
