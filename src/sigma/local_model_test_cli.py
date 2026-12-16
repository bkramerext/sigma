"""Private local diagnostic handoff; the CLI never acquires browser credentials."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
import time
import webbrowser
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID, uuid4

from sigma.local_config import load_local_config
from sigma.local_gemini_config import LOCAL_ORIGIN, _private_root, auth_root, ordinary_local

_TTL = 120
_STATE = re.compile(r"^[0-9a-f]{32}$")
_PATH = "/api/ai/providers/model-test/cli-diagnose"


def _directory(state: str) -> Path:
    if not _STATE.fullmatch(state):
        raise ValueError("Invalid local diagnostic handoff.")
    root = auth_root()
    _private_root(root)
    directory = root / (".model-test-" + state)
    _private_root(directory)
    return directory


def _read(path: Path) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > 16384
        ):
            raise ValueError("Invalid local diagnostic handoff.")
        value = json.loads(stream.read(16385))
    if not isinstance(value, dict):
        raise TypeError("Invalid local diagnostic handoff.")
    return value


def _request(state: str) -> dict:
    directory = _directory(state)
    data = _read(directory / "request.json")
    if (
        data.get("slot") not in ("primary", "secondary")
        or type(data.get("created")) is not int
        or not 0 <= time.time() - data["created"] <= _TTL
        or type(data.get("status_only")) is not bool
        or str(UUID(data["operation_id"])) != data["operation_id"]
        or UUID(data["operation_id"]).version != 4
        or (
            data.get("window") is not None
            and (not isinstance(data["window"], str) or not _STATE.fullmatch(data["window"]))
        )
        or (directory / "result.json").exists()
    ):
        raise ValueError("Local diagnostic handoff expired or invalid.")
    return data


def pending(state: str) -> dict:
    data = _request(state)
    if (_directory(state) / "claim").exists():
        raise ValueError("Local diagnostic already claimed.")
    return data


def claim(state: str) -> None:
    """Only the winning POST may perform diagnostic work."""
    pending(state)
    directory = _directory(state)
    fd = os.open(
        directory / "claim", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
    )
    os.close(fd)
    _request(state)


def publish(state: str, result: dict) -> None:
    """Publish a fully written result by rename, leaving no transient file."""
    directory = _directory(state)
    _request(state)
    if not (directory / "claim").is_file():
        raise ValueError("Local diagnostic has not been claimed.")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=directory, delete=False
        ) as stream:
            temporary = Path(stream.name)
            json.dump(result, stream)
            stream.flush()
            os.fsync(stream.fileno())
        # Only the exclusive claimant can reach publication. Rename removes
        # the temporary name before the reader sees the completed result.
        os.replace(temporary, directory / "result.json")
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def handoff(slot: str, operation_id: str, status_only: bool, window: str | None):
    root = auth_root()
    _private_root(root)
    state = secrets.token_hex(16)
    directory = root / (".model-test-" + state)
    directory.mkdir(mode=0o700)
    try:
        fd = os.open(directory / "request.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(
                {
                    "slot": slot,
                    "operation_id": operation_id,
                    "status_only": status_only,
                    "window": window,
                    "created": int(time.time()),
                },
                stream,
            )
        pending(state)
        yield state
    finally:
        # Timeout may overlap an in-flight publisher. Never let cleanup
        # replace a completed diagnostic or emit a second JSON response.
        shutil.rmtree(directory, ignore_errors=True)


def run(slot: str, operation_id: str | None, window: str | None) -> int:
    """Use a signed-in local browser to approve metadata-only diagnosis."""
    result = {"status": "diagnostic_unavailable", "generation_verified": False}
    code = 2
    try:
        load_local_config()
        if not ordinary_local():
            raise ValueError("Local diagnostic only.")
        with handoff(slot, operation_id or str(uuid4()), operation_id is not None, window) as state:
            params = {"state": state}
            if window is not None:
                params["sigma_window"] = window
            url = LOCAL_ORIGIN + _PATH + "?" + urlencode(params)
            print("Approve the diagnostic in your signed-in SIGMA browser.", file=sys.stderr)
            if not webbrowser.open(url, new=2):
                print("Open this local diagnostic URL: " + url, file=sys.stderr)
            deadline = time.monotonic() + _TTL
            while time.monotonic() < deadline:
                try:
                    result = _read(_directory(state) / "result.json")
                except FileNotFoundError:
                    time.sleep(0.25)
                    continue
                code = 0 if result.get("status") == "model_responded" else 1
                break
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        result = {"status": "diagnostic_unavailable", "generation_verified": False}
        code = 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return code
