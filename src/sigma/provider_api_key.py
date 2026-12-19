"""Registered direct OpenAI key credentials in the existing owner store.

Independent of the legacy selected mode and ChatGPT account. No provider I/O,
ambient key, sponsor credential, or automatic migration of legacy keys.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from uuid import uuid4

from sigma import ai_store, cloud_auth, cloud_workspaces
from sigma.openai_connection import AuthContext
from sigma.projects import ProjectError
from sigma.provider_lifecycle import BrowserAuthority, FencedRole, role_fence
from sigma.provider_settings import ProviderSettings

_RECORD = "registered_api_key"


@dataclass(frozen=True, repr=False)
class ApiKeyCredential:
    context: AuthContext
    generation: str


def _workspace(browser: BrowserAuthority) -> cloud_workspaces.Workspace:
    verified = BrowserAuthority.verify(browser.proof)
    workspace = cloud_workspaces.current()
    if (
        not cloud_auth.config().local
        or verified.owner != browser.owner
        or verified.generation != browser.generation
        or workspace is None
        or workspace.guest
        or workspace.verified_subject != browser.owner
    ):
        raise ProjectError("Direct API-key configuration is unavailable.")
    return workspace


def _record(state: Mapping) -> tuple[str | None, str]:
    if _RECORD not in state:
        return None, "0"
    value = state[_RECORD]
    if not isinstance(value, dict) or set(value) != {"token", "generation"}:
        raise ProjectError("Direct API-key credential record is invalid.")
    token = value["token"]
    generation = value["generation"]
    if (
        not isinstance(generation, str)
        or len(generation) != 32
        or any(c not in "0123456789abcdef" for c in generation)
        or (token is not None and not _valid_key(token))
    ):
        raise ProjectError("Direct API-key credential record is invalid.")
    return token, generation


def _valid_key(value: object) -> bool:
    return (
        isinstance(value, str)
        and 20 <= len(value) <= 1024
        and value.isascii()
        and all(33 <= ord(c) <= 126 for c in value)
    )


def credential_from_state(
    workspace: cloud_workspaces.Workspace, state: Mapping
) -> ApiKeyCredential | None:
    """Called under the existing owner-store writer lock."""
    token, generation = _record(state)
    if token is None:
        return None
    return ApiKeyCredential(
        AuthContext(
            token=token,
            mode="api_key",
            status="connected",
            identity=f"cloud_personal_api_key:{workspace.subject_hash}",
        ),
        generation,
    )


@asynccontextmanager
async def credential_fence(browser: BrowserAuthority) -> AsyncIterator[ApiKeyCredential | None]:
    """Hold the existing owner-store lock through a caller's subsequent role fence.

    A dispatch caller must revalidate the role, selection, and exact generation
    before claiming. Do not acquire the auth DB lock before this store lock.
    """
    workspace = _workspace(browser)
    path = ai_store.personal_directory_for_subject(browser.owner)
    denial: ProjectError | None = None
    async with ai_store.transaction_at(path) as state:
        try:
            yield credential_from_state(workspace, state)
        except ProjectError as exc:
            denial = exc
    if denial is not None:
        raise denial


def _require_configuration_allowed(live: FencedRole) -> None:
    # Match inventory's forced-Sponsored restriction under the live role lock.
    # This is local only, as checked by _workspace, and does not query a provider.
    cfg = cloud_auth.config()
    principal = live.principal
    if cloud_auth._local_sponsored_test_mode(cfg) and cloud_auth._sponsorship_eligibility_in_db(
        live.database, cfg, principal.subject, principal.email, principal.role
    ):
        raise ProjectError("Direct API-key configuration is unavailable.")


async def key_status(browser: BrowserAuthority) -> dict:
    """Safe configuration metadata only, never the key or an entitlement claim."""
    _workspace(browser)
    path = ai_store.personal_directory_for_subject(browser.owner)
    async with ai_store.transaction_at(path) as state:
        with role_fence(browser) as live:
            _require_configuration_allowed(live)
            token, revision = _record(state)
            return {
                "configured": token is not None,
                "revision": revision,
                "key_length": len(token or ""),
            }


async def configure_key(
    browser: BrowserAuthority,
    store: ProviderSettings,
    *,
    key: str | None,
    expected_revision: str,
    expected_key_revision: str,
) -> dict:
    """Enroll/rotate/remove explicitly without touching either selected PMT.

    None removes the credential. A tombstone revision prevents ABA on removal
    followed by re-enrollment, even when the same key is supplied again.
    """
    _workspace(browser)
    if key is not None and not _valid_key(key):
        raise ProjectError("Enter a valid API key.")
    path = ai_store.personal_directory_for_subject(browser.owner)
    denial: ProjectError | None = None
    result: dict = {}
    async with ai_store.transaction_at(path) as state:
        try:
            with (
                role_fence(browser) as live,
                store.disconnect_revision_fence(browser.owner, expected_revision) as current,
            ):
                _require_configuration_allowed(live)
                _, revision = _record(state)
                if not current or revision != expected_key_revision:
                    raise ProjectError("Provider configuration changed. Refresh and retry.")
                generation = uuid4().hex
                replacement = dict(state)
                replacement[_RECORD] = {"token": key, "generation": generation}
                # Commit while all three fences are still held. Leave the
                # yielded original unchanged so transaction_at does not perform
                # a second write after the role/selection locks are released.
                ai_store.write(path / "credentials.json", replacement)
                result = {
                    "configured": key is not None,
                    "revision": generation,
                    "key_length": len(key or ""),
                }
        except ProjectError as exc:
            denial = exc
    if denial is not None:
        raise denial
    return result
