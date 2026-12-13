"""Durable ordinary-local admission preference; independent of credentials."""

import fcntl
import json
import os
import stat
import tempfile
from pathlib import Path
from uuid import uuid4

from sigma import cloud_auth, personal_browser, project_types
from sigma.projects import ProjectError


def applicable() -> bool:
    cfg = cloud_auth.config()
    return (
        (not cfg.enabled or cfg.local)
        and not cloud_auth._mock_enabled(cfg)
        and not personal_browser.enabled()
        and not cloud_auth._local_sponsored_test_mode(cfg)
    )


def _path() -> Path:
    return project_types._store_path().parent / ".sigma-local-model-selection.json"


def _read(path: Path) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {"enabled": True, "revision": "initial"}
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > 1024
        ):
            raise ProjectError("Local model selection storage is unsafe.")
        result = json.loads(stream.read(1025))
    if (
        not isinstance(result, dict)
        or type(result.get("enabled")) is not bool
        or not isinstance(result.get("revision"), str)
        or not result["revision"]
    ):
        raise ProjectError("Local model selection storage is invalid.")
    return result


def current() -> dict:
    try:
        return _read(_path())
    except (OSError, ValueError) as exc:
        raise ProjectError("Local model selection storage is unavailable.") from exc


def permits_admission() -> bool:
    return not applicable() or current()["enabled"] is True


def update(enabled: bool, expected_revision: str) -> dict | None:
    path = _path()
    fd = os.open(
        path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "rb") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ProjectError("Local model selection lock is unsafe.")
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = _read(path)
        if current["revision"] != expected_revision:
            return None
        state = {"enabled": enabled, "revision": uuid4().hex}
        fd, temporary = tempfile.mkstemp(prefix=".sigma-local-model-selection-", dir=path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(state, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return state
