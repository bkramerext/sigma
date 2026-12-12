"""Durable per-project registered conversion request checkpoints.

Pending records survive cancellation and process death. A completed record is
only published after native settlement and domain publication. A crash between
the two publications deliberately leaves a non-replayable pending request.
"""

import json
import os
import re
from pathlib import Path
from typing import Any

from sigma.projects import (
    ProjectError,
    _stage,
    inspect_project,
    project_write_lock,
    save_project_artifacts,
)

MAX_RECORD_BYTES = 2_000_000


def _member(operation_id: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", operation_id):
        raise ProjectError("Invalid text conversion request identifier.")
    return f"artifacts/text-conversion/{operation_id}.json"


def _path(path: str, operation_id: str) -> tuple[Path, str]:
    view = inspect_project(path)
    return Path(view.path), _member(operation_id)


def read(path: str, operation_id: str) -> dict[str, Any] | None:
    from sigma.project_bundle import read_file

    project, member = _path(path, operation_id)
    if project.suffix == ".json":
        try:
            bundle = json.loads(project.read_text(encoding="utf-8"))
            if member not in bundle["files"]:
                return None
            raw = read_file(project, member)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ProjectError("Conversion request ledger is unreadable.") from exc
    else:
        target = project / member
        if any(p.is_symlink() for p in (target, target.parent, target.parent.parent)):
            raise ProjectError("Conversion request ledger is unsafe.")
        if not target.exists():
            return None
        if not target.is_file() or target.stat().st_size > MAX_RECORD_BYTES:
            raise ProjectError("Conversion request ledger is invalid.")
        raw = target.read_bytes()
    try:
        if len(raw) > MAX_RECORD_BYTES:
            raise ValueError("oversized")
        value = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise ProjectError("Conversion request ledger is invalid.") from exc
    if (
        not isinstance(value, dict)
        or value.get("operation_id") != operation_id
        or value.get("status") not in {"pending", "completed"}
    ):
        raise ProjectError("Conversion request ledger identity changed.")
    return value


def _write(path: str, operation_id: str, record: dict[str, Any]) -> None:
    project, member = _path(path, operation_id)
    raw = json.dumps(record, ensure_ascii=False, sort_keys=True).encode()
    if len(raw) > MAX_RECORD_BYTES:
        raise ProjectError("Conversion request ledger exceeds its storage bound.")
    if project.suffix == ".json":
        save_project_artifacts(project, {member: raw})
        return
    target = project / member
    for directory in (target.parent.parent, target.parent):
        if directory.is_symlink():
            raise ProjectError("Conversion request ledger is unsafe.")
        directory.mkdir(mode=0o700, exist_ok=True)
        if not directory.is_dir():
            raise ProjectError("Conversion request ledger is unsafe.")
    if target.is_symlink():
        raise ProjectError("Conversion request ledger is unsafe.")
    staged = _stage(target.parent, raw)
    try:
        os.replace(staged, target)
        fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        staged.unlink(missing_ok=True)


def reserve(path: str, operation_id: str, marker: dict[str, Any], verify_source):
    with project_write_lock(path):
        verify_source()
        previous = read(path, operation_id)
        if previous is not None:
            expected = {key: value for key, value in marker.items() if key not in {
                "status", "attempt_id"
            }}
            if any(previous.get(key) != value for key, value in expected.items()):
                raise ProjectError("Conversion request identifier belongs to a different request.")
            if previous["status"] != "completed" or not isinstance(previous.get("result"), dict):
                raise ProjectError("Conversion request may already have reached the provider.")
            return previous["result"]
        _write(path, operation_id, marker)
        return None


def complete(path: str, operation_id: str, marker: dict[str, Any], result, verify_source):
    with project_write_lock(path):
        verify_source()
        if read(path, operation_id) != marker:
            raise ProjectError("Conversion request reservation changed.")
        _write(path, operation_id, {**marker, "status": "completed", "result": result})
