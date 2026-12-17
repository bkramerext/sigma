"""Owner-only, atomic application credentials. Never stored in a research project."""

import asyncio
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any
from uuid import uuid4

from sigma.personal_vault import Vault, VaultError
from sigma.projects import ROOT, ProjectError
from sigma.ui_instance import private_directory

_DIRECTORY_OVERRIDE: ContextVar[Path | None] = ContextVar("sigma_ai_store_directory", default=None)


def _personal_directory(identity: str) -> Path:
    root = sponsor_directory() / "personal-users"
    try:
        private_directory(root)
        path = root / identity
        private_directory(path)
    except (OSError, RuntimeError):
        raise ProjectError("Cannot open private personal ChatGPT storage.") from None
    return path


def personal_directory_for_subject(subject: str) -> Path:
    """Return the private credential directory bound to a verified Google subject."""
    identity = hashlib.sha256(b"sigma-cloud-workspace-v1\0" + subject.encode()).hexdigest()
    return _personal_directory(identity)


def sponsor_directory() -> Path:
    """Return the SIGMA-owned sponsor store, independent of request identity."""
    from sigma import cloud_workspaces

    if cloud_workspaces.enabled():
        # Hosted sponsor storage is explicit and never uses the local operator's store.
        override = os.environ.get("SIGMA_CLOUD_CHATGPT_AUTH_HOME", "")
        if not override:
            raise ProjectError("Hosted ChatGPT sponsor storage is not configured.")
    else:
        override = os.environ.get("SIGMA_AUTH_HOME")
    if override:
        path = Path(override)
        if (
            not path.is_absolute()
            or path.resolve().is_relative_to(ROOT)
            or any(part.endswith(".sigma") for part in path.resolve().parts)
        ):
            raise ProjectError(
                "SIGMA_AUTH_HOME must be an absolute private directory outside projects."
            )
        # The explicit override's parent must exist; never create an unexpected tree.
    else:
        parent = Path.home().resolve() / ".config"
        if not parent.exists():
            parent.mkdir(mode=0o700)
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise ProjectError("Unsafe SIGMA configuration parent directory.")
        path = parent / "sigma"
    try:
        private_directory(path)
    except (OSError, RuntimeError):
        raise ProjectError(
            "Cannot open private SIGMA account storage. Check directory ownership/0700 permissions."
        ) from None
    return path


def directory() -> Path:
    """Select local, current-user, or (outside a user request) sponsor storage."""
    override = _DIRECTORY_OVERRIDE.get()
    if override is not None:
        return override
    from sigma import cloud_workspaces

    if cloud_workspaces.enabled():
        workspace = cloud_workspaces.current()
        if workspace is not None:
            return _personal_directory(workspace.subject_hash)
        return sponsor_directory()
    from sigma import cloud_auth

    cfg = cloud_auth.config()
    principal = cloud_auth.current_principal()
    if cfg.enabled and cfg.local and principal is not None:
        return personal_directory_for_subject(principal.subject)
    return sponsor_directory()


@contextmanager
def use_directory(path: Path):
    """Bind existing auth services to a specific server-side account store."""
    token: Token[Path | None] = _DIRECTORY_OVERRIDE.set(path)
    try:
        yield
    finally:
        _DIRECTORY_OVERRIDE.reset(token)


def _shared_vault(path: Path) -> tuple[Vault, str] | None:
    """Opt-in encrypted storage, used exclusively inside shared Personal POC."""
    if os.environ.get("SIGMA_PERSONAL_SHARED_VAULT") != "1":
        return None
    workspaces = Path(os.environ.get("SIGMA_PERSONAL_SHARED_WORKSPACES", ""))
    records = Path(os.environ.get("SIGMA_PERSONAL_SHARED_RECORDS", ""))
    key = Path(os.environ.get("SIGMA_PERSONAL_SHARED_KEY_FILE", ""))
    if (
        not all(p.is_absolute() for p in (workspaces, records, key))
        or path.name != "credentials.json"
        or path.parent.parent != workspaces
        or not re.fullmatch(r"[0-9a-f]{32}", path.parent.name)
    ):
        raise ProjectError("Unsafe shared Personal credential path")
    return Vault(records, key), path.parent.name


def _blank_credentials() -> dict[str, Any]:
    return {
        "version": 1,
        "ext_agent_host_id": "urn:uuid:" + str(uuid4()),
        "mode": "chatgpt",
        "active": None,
        "accounts": {},
        "welcome_seen": False,
    }


def _validate_credentials(value: Any) -> dict[str, Any]:
    # The encrypted store needs the same schema checks as the legacy local
    # store. A valid AES-GCM envelope can still contain malformed or outdated
    # JSON; never silently turn a bad record into an empty account.
    if (
        not isinstance(value, dict)
        or value.get("version") != 1
        or value.get("mode") not in {"chatgpt", "api_key"}
        or not isinstance(value.get("accounts"), dict)
        or not isinstance(value.get("ext_agent_host_id"), str)
        or not value["ext_agent_host_id"].startswith("urn:uuid:")
    ):
        raise ValueError("Invalid Personal credential record schema")
    return value


def read(path: Path) -> dict[str, Any]:
    sealed = _shared_vault(path)
    if sealed is not None:
        vault, workspace_id = sealed
        try:
            value = vault.read(workspace_id)
            return _blank_credentials() if value is None else _validate_credentials(value)
        except VaultError as exc:
            raise ProjectError("Encrypted Personal credentials are unavailable.") from exc
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return _blank_credentials()
    with os.fdopen(descriptor, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError()
        raw = stream.read(1000001)
        if len(raw) > 1000000:
            raise ValueError()
        value = json.loads(raw)
    return _validate_credentials(value)


def write(path: Path, value: dict[str, Any]) -> None:
    sealed = _shared_vault(path)
    if sealed is not None:
        vault, workspace_id = sealed
        try:
            vault.write(workspace_id, value)
        except VaultError as exc:
            raise ProjectError("Cannot persist encrypted Personal credentials.") from exc
        return
    encoded = json.dumps(value).encode("utf-8")
    if len(encoded) > 1000000:
        raise ProjectError("Account storage limit reached; existing credentials were retained.")
    fd, temporary = tempfile.mkstemp(prefix=".credentials-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(encoded.decode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        Path(temporary).unlink(missing_ok=True)


@asynccontextmanager
async def transaction_at(path: Path):
    """Cross-process serialization also covers rotating-token network exchanges."""
    fd = None
    try:
        fd = os.open(path / "credentials.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError()
        async with asyncio.timeout(30):
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    await asyncio.sleep(0.05)
        state_path = path / "credentials.json"
        value = read(state_path)
        if "prepared_personal_selection" in value:
            from sigma.personal_staged_auth import recover_selection

            recover_selection(state_path, value)
        if "prepared_direct_key_selection" in value:
            from sigma.provider_draft_publication import recover_direct_key_selection

            recover_direct_key_selection(state_path, value)
        # Expire private, uncommitted key drafts under the owner lock, even
        # when the obsolete browser never returns. This never touches ledger
        # evidence or committed credentials.
        if "registered_api_key_drafts" in value:
            from sigma.provider_key_draft import sweep_expired_drafts

            if sweep_expired_drafts(value, now=time.time()):
                write(state_path, value)
        # Persist a newly allocated host ID even before first authorization.
        sealed = _shared_vault(state_path)
        first_write = (
            not (sealed[0].root / (sealed[1] + ".sealed")).exists()
            if sealed is not None
            else not state_path.exists()
        )
        if first_write:
            write(state_path, value)
        previous = json.dumps(value, sort_keys=True)
        yield value
        if json.dumps(value, sort_keys=True) != previous:
            write(state_path, value)
    except (OSError, ValueError, TypeError, KeyError, TimeoutError):
        raise ProjectError(
            "Cannot safely read/write SIGMA account storage. Check owned 0700 directory/0600 files; existing credentials were not printed."
        ) from None
    finally:
        if fd is not None:
            os.close(fd)


@asynccontextmanager
async def transaction():
    async with transaction_at(directory()) as state:
        yield state


@asynccontextmanager
async def sponsor_transaction():
    """Access the designated sponsor store without inheriting user context."""
    async with transaction_at(sponsor_directory()) as state:
        yield state
