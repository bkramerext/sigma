"""Relocation probes for a genuinely claimed synthetic bounded-arm Session.

Called by the integrated fixture after a real local registry claim/start and
a quiescent saved checkpoint. No fabricated marker or registry entry.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from sigma import research_sessions as sessions
from sigma.projects import ProjectError
from sigma.rq_bounded_admission import (
    KEY,
    local_projects_root,
    validate_execution_record,
    validate_saved_arm,
)


async def assert_relocated_arm_denied(path: str, session_id: str) -> None:
    """Actual public Resume/Repair reject raw copies before auth or worker launch."""
    origin = Path(path).resolve()
    root = local_projects_root().resolve()
    assert origin.suffix == ".sigma" and origin.is_relative_to(root)
    record = sessions._read(str(origin), session_id)
    assert record["status"] == "paused"
    marker = validate_saved_arm(record, str(origin))
    assert marker["session_id"] == session_id
    member = origin / "research-sessions" / f"{session_id}.json"
    saved = member.read_bytes()
    registry = root / ".rq-bounded-arms"
    claim = registry / f"{marker['slot_id']}.json"
    claim_bytes = claim.read_bytes()
    assert json.loads(claim_bytes)["claimed"] is True
    registry_before = {entry.name: entry.read_bytes() for entry in registry.glob("*.json")}

    for variant in ("relocated", "rekeyed", "marker_removed"):
        destination = root / f"relocation-probe-{uuid4()}.sigma"
        try:
            # Deliberate raw filesystem bypass of the public archival fence.
            # Only a synthetic fixture may call this helper.
            shutil.copytree(origin, destination)
            target = destination / "research-sessions" / member.name
            altered = json.loads(target.read_bytes())
            altered["project_path"] = str(destination)
            copied_id = session_id
            if variant == "rekeyed":
                copied_id = str(uuid4())
                altered["id"] = copied_id
                altered["idempotency_key"] = str(uuid4())
                project = destination / "project.json"
                document = json.loads(project.read_bytes())
                document["id"] = str(uuid4())
                altered["project_id"] = document["id"]
                project.write_text(json.dumps(document))
                target.unlink()
                target = destination / "research-sessions" / f"{copied_id}.json"
            elif variant == "marker_removed":
                # A copied registered project cannot fall back to legacy mode.
                altered.pop(KEY)
            target.write_text(json.dumps(altered))
            copied_bytes = target.read_bytes()
            readback = sessions._read(str(destination), copied_id)
            assert readback == altered
            if variant != "marker_removed":
                assert readback[KEY] == marker
            try:
                validate_execution_record(readback, str(destination))
            except ProjectError as exc:
                assert "bounded arm" in str(exc).lower(), str(exc)
            else:
                raise AssertionError("Relocated bounded arm passed registry validation")
            # Do not mock the registry, storage, or public admission guard.
            # Capacity is unrelated to the test; prohibit auth and worker I/O.
            with (
                patch("sigma.memory_guard.require_capacity"),
                patch.object(sessions, "auth_context") as auth,
                patch.object(sessions, "_worker") as worker,
            ):
                for action in ("resume", "repair"):
                    try:
                        await sessions.control_session(str(destination), copied_id, action)
                    except ProjectError as exc:
                        assert "bounded arm" in str(exc).lower(), str(exc)
                    else:
                        raise AssertionError(f"Relocated arm accepted {action}")
                auth.assert_not_called()
                worker.assert_not_called()
            assert target.read_bytes() == copied_bytes
            assert member.read_bytes() == saved
            assert claim.read_bytes() == claim_bytes
            assert {entry.name: entry.read_bytes() for entry in registry.glob("*.json")} == (
                registry_before
            )
        finally:
            if destination.exists():
                shutil.rmtree(destination)
    assert validate_saved_arm(sessions._read(str(origin), session_id), str(origin)) == marker
