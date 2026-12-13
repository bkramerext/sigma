"""Protected local OAuth setup data; never creates external Google credentials."""

from __future__ import annotations

import fcntl
import json
import os
import secrets
import stat
import tempfile
from pathlib import Path

from sigma.config_secrets import validate_secret

LOCAL_ORIGIN = "http://127.0.0.1:5173"
_MANIFEST = "gemini-setup.json"
_KEY = "gemini-vault.key"
_ALLOWED = {
    "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL",
    "GOOGLE_OIDC_CLIENT_ID",
    "GOOGLE_OIDC_CLIENT_SECRET_FILE",
    "GOOGLE_GEMINI_OAUTH_CLIENT_ID",
    "GOOGLE_GEMINI_OAUTH_CLIENT_SECRET_FILE",
}


def local_launch_defaults() -> dict[str, str]:
    return {
        "SIGMA_CLOUD_AUTH_ENABLED": "true",
        "SIGMA_CLOUD_AUTH_LOCAL": "true",
        "SIGMA_CLOUD_PUBLIC_ORIGIN": LOCAL_ORIGIN,
        "SIGMA_CLOUD_AUTH_HOME": str(Path.home() / ".sigma" / "local-cloud-auth"),
    }


def ordinary_local() -> bool:
    truthy = {"1", "true", "yes"}
    return os.environ.get("SIGMA_STORAGE_BACKEND", "").strip().casefold() != "persistent_disk" and (
        os.environ.get("SIGMA_CLOUD_AUTH_ENABLED", "").strip().casefold() not in truthy
        or os.environ.get("SIGMA_CLOUD_AUTH_LOCAL", "").strip().casefold() in truthy
    )


def auth_root() -> Path:
    return Path(
        os.environ.get("SIGMA_CLOUD_AUTH_HOME", local_launch_defaults()["SIGMA_CLOUD_AUTH_HOME"])
    )


def _private_root(root: Path, *, create: bool = False) -> None:
    if not root.is_absolute():
        raise ValueError("Invalid private authentication directory.")
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Unsafe private authentication directory.")


def _read_manifest(root: Path) -> dict[str, str]:
    try:
        _private_root(root)
        fd = os.open(root / _MANIFEST, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > 16384
        ):
            raise ValueError("Unsafe managed OAuth configuration.")
        value = json.loads(stream.read(16385))
    if not isinstance(value, dict) or any(
        key not in _ALLOWED or not isinstance(item, str) or not item for key, item in value.items()
    ):
        raise ValueError("Invalid managed OAuth configuration.")
    for key, item in value.items():
        if key.endswith("_FILE"):
            path = Path(item)
            if path.parent != root:
                raise ValueError("Unsafe managed OAuth secret path.")
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise ValueError("Unsafe managed OAuth secret.")
    return value


def load_managed_config() -> None:
    """Shell and checkout dotenv always win, including explicit empty values."""
    if not ordinary_local():
        return
    root = auth_root()
    try:
        values = _read_manifest(root)
        for name, value in values.items():
            if name.endswith("_FILE") and name.removesuffix("_FILE") in os.environ:
                continue
            os.environ.setdefault(name, value)
        key = root / _KEY
        if key.is_file():
            os.environ.setdefault("SIGMA_GEMINI_VAULT_KEY_FILE", str(key))
    except (OSError, ValueError):
        # Do not inject partial or unverified credentials. Setup reports the
        # protected storage issue explicitly; ordinary ChatGPT can still start.
        return


def _sync_directory(root: Path) -> None:
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _new_file(root: Path, prefix: str, data: bytes) -> Path:
    fd, name = tempfile.mkstemp(prefix=prefix, dir=root)
    path = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def persist_credentials(values: dict[str, str], credentials: dict[str, str]) -> None:
    """Append missing values only, atomically publish references, never replace secrets."""
    # Validate every supplied secret before creating any credential files.
    for name, secret in credentials.items():
        validate_secret(name, secret)
    root = auth_root()
    _private_root(root, create=True)
    fd = os.open(root / "gemini-setup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "rb") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Unsafe managed OAuth lock.")
        fcntl.flock(lock, fcntl.LOCK_EX)
        existing = _read_manifest(root)
        if any(name in existing or name in os.environ for name in values):
            raise ValueError("OAuth configuration changed; rerun setup.")
        if any(
            name in os.environ or name + "_FILE" in os.environ or name + "_FILE" in existing
            for name in credentials
        ):
            raise ValueError("OAuth credentials already exist; rerun setup.")
        files: list[Path] = []
        published = False
        try:
            for name, secret in credentials.items():
                path = _new_file(root, "oauth-secret-", secret.encode("utf-8"))
                files.append(path)
                values[name + "_FILE"] = str(path)
            _sync_directory(root)
            manifest = _new_file(root, "oauth-config-", json.dumps({**existing, **values}).encode())
            files.append(manifest)
            os.replace(manifest, root / _MANIFEST)
            published = True
            _sync_directory(root)
        finally:
            if not published:
                for path in files:
                    path.unlink(missing_ok=True)
    load_managed_config()


def provision_key() -> None:
    """Create only the default missing key; never replace a key or orphan grants."""
    root = auth_root()
    _private_root(root, create=True)
    if "SIGMA_GEMINI_VAULT_KEY_FILE" in os.environ:
        return
    key = root / _KEY
    if key.exists() or key.is_symlink():
        load_managed_config()
        return
    vault = root / "gemini-vault"
    if vault.exists() or vault.is_symlink():
        _private_root(vault)
        if any(vault.iterdir()):
            raise ValueError(
                "Existing Gemini vault has no configured key; restore its original key."
            )
    candidate = _new_file(root, "gemini-key-", secrets.token_bytes(32))
    try:
        try:
            os.link(candidate, key, follow_symlinks=False)
        except FileExistsError:
            pass
        _sync_directory(root)
    finally:
        candidate.unlink(missing_ok=True)
    load_managed_config()
