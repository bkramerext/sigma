"""Immutable research-session ancestry for newly rekeyed project history."""

from typing import Any

from sigma.projects import ProjectError

_ERROR = "Historical research session lineage is unavailable."


def _identifier(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 128:
        raise ProjectError(_ERROR)
    return value


def history_origins(record: dict[str, Any]) -> tuple[str, ...]:
    """Read every known ancestor; never silently drop malformed lineage."""
    current = _identifier(record.get("id"))
    values: list[str] = []
    marker = record.get("continuation_history_origin")
    if marker is not None:
        if not isinstance(marker, dict) or marker.get("kind") != "rekeyed_copy":
            raise ProjectError(_ERROR)
        values.append(_identifier(marker.get("session_id")))
        ancestors = marker.get("ancestors", [])
        if not isinstance(ancestors, list):
            raise ProjectError(_ERROR)
        values.extend(_identifier(value) for value in ancestors)
    if record.get("imported_via_bundle") is True or "source_session_id" in record:
        values.append(_identifier(record.get("source_session_id")))
    if current in values:
        raise ProjectError(_ERROR)
    return tuple(dict.fromkeys(values))


def root_project_id(record: dict[str, Any]) -> str | None:
    """Do not infer the root project from a previously rekeyed copy."""
    origins = history_origins(record)
    if not origins:
        return _identifier(record.get("project_id"))
    marker = record.get("continuation_history_origin")
    if isinstance(marker, dict) and marker.get("project_id") is not None:
        return _identifier(marker["project_id"])
    return None


def rekeyed_origin(record: dict[str, Any]) -> dict[str, Any]:
    """Use the pre-rewrite record: substitutions must never rekey ancestry."""
    current = _identifier(record.get("id"))
    origins = history_origins(record)
    return {
        "kind": "rekeyed_copy",
        "session_id": origins[0] if origins else current,
        "project_id": root_project_id(record),
        "ancestors": list(dict.fromkeys((*origins, current))),
    }
