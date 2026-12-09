"""Deterministic publication style defaults, independent of research behavior."""

from collections.abc import Mapping
from typing import Literal

PublicationStyle = Literal["academic", "report"]

BUILTIN_DEFAULTS: Mapping[str, PublicationStyle] = {
    "biology": "report",
    "chemistry": "academic",
    "computer_science": "academic",
    "economics": "academic",
    "engineering": "report",
    "law": "report",
    "literature": "report",
    "mathematical": "academic",
    "medical": "report",
    "military": "report",
    "philosophy": "report",
    "physics": "academic",
    "religion": "report",
}


def default_for_type(identifier: str, bases: Mapping[str, str | None]) -> PublicationStyle:
    """Resolve canonical type ancestry, without names or behavior heuristics."""
    seen: set[str] = set()
    current: str | None = identifier
    while current is not None and current not in seen:
        if current in BUILTIN_DEFAULTS:
            return BUILTIN_DEFAULTS[current]
        seen.add(current)
        current = bases.get(current)
    return "report"


def snapshot_default(identifier: str, snapshot: Mapping[str, object] | None) -> PublicationStyle:
    """A shared/imported snapshot is independent of the reader's catalog."""
    if identifier in BUILTIN_DEFAULTS:
        return BUILTIN_DEFAULTS[identifier]
    if snapshot is None or snapshot.get("id") != identifier:
        return "report"
    saved = snapshot.get("publication_style_default")
    if saved == "academic":
        return "academic"
    if saved == "report":
        return "report"
    # A legacy snapshot can identify a direct canonical base, but it does
    # not prove transitive ancestry. Never resolve from a foreign catalog.
    parent = snapshot.get("based_on")
    return BUILTIN_DEFAULTS.get(parent, "report") if isinstance(parent, str) else "report"


def effective_style(
    selected: PublicationStyle | None,
    identifier: str,
    snapshot: Mapping[str, object] | None,
) -> PublicationStyle:
    return selected if selected is not None else snapshot_default(identifier, snapshot)
