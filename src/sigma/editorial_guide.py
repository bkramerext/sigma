"""Canonical, versioned publication guidance packaged with SIGMA."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from importlib.resources import files
from typing import Any

from sigma.projects import ProjectError

RESOURCE = "EDITORIAL_GUIDE.md"
MAX_CHARS = 16_000
# Retain historical digests when advancing the packaged guide version.
# Imported snapshots cannot establish instruction authority with a self-signed hash.
KNOWN_GUIDES = {
    "1.0": "33483b73e41279cd18f68300835545844486e910a3eadad82cd5cc86ed6a8abf",
    "1.1": "2d642704c6e93132c180ac991c65c4fd573b4a55df6c107a4d692f58328ec77c",
    "1.2": "c15116ff87a9cb2d2f32fa99373eed998c1344f04db12f328a4593694e4dd465",
    "1.3": "e9bb2d3e1e9c624c0d3c98cd0e937a3a585be2f04804d8d408876f50ba713035",
}
SECTIONS = (
    "Purpose and authority",
    "Findings and reasoning",
    "Voice and prose",
    "Evidence, sources and illustrations",
    "Coherence and revision",
    "Editorial acceptance",
)


def _version(markdown: Any) -> str:
    if (
        not isinstance(markdown, str)
        or not markdown.startswith("# SIGMA Editorial Guide\n")
        or "\x00" in markdown
        or len(markdown) > MAX_CHARS
    ):
        raise ProjectError("SIGMA Editorial Guide is invalid")
    match = re.search(r"^Version: ([0-9]+(?:\.[0-9]+)*)$", markdown, re.MULTILINE)
    if match is None or any(
        f"\n## {index}. {heading}\n" not in markdown for index, heading in enumerate(SECTIONS, 1)
    ):
        raise ProjectError("SIGMA Editorial Guide version or required sections are invalid")
    return match.group(1)


def validate(snapshot: Any) -> dict[str, str]:
    """Verify frozen bytes without substituting today's packaged guide."""
    if not isinstance(snapshot, dict) or set(snapshot) != {"markdown", "version", "sha256"}:
        raise ProjectError("Frozen paper Editorial Guide is invalid")
    markdown = snapshot["markdown"]
    if (
        _version(markdown) != snapshot["version"]
        or hashlib.sha256(markdown.encode("utf-8")).hexdigest() != snapshot["sha256"]
        or KNOWN_GUIDES.get(snapshot["version"]) != snapshot["sha256"]
    ):
        raise ProjectError("Frozen paper Editorial Guide version or hash mismatch")
    return {
        "markdown": markdown,
        "version": snapshot["version"],
        "sha256": snapshot["sha256"],
    }


def frozen_snapshot() -> dict[str, str]:
    """Read the single mandatory resource; fail explicitly if unavailable."""
    try:
        markdown = files("sigma").joinpath(RESOURCE).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise ProjectError("Packaged SIGMA Editorial Guide is missing or unreadable") from exc
    return validate(
        {
            "markdown": markdown,
            "version": _version(markdown),
            "sha256": hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
        }
    )


def instructions(package: Mapping[str, Any]) -> str:
    """Deliver the exact guide, never as evidence or a user-editable override."""
    if "editorial_guide" not in package:
        return ""  # Historical runs never recorded this resource.
    snapshot = validate(package["editorial_guide"])
    return (
        "\n\nMANDATORY FROZEN SIGMA EDITORIAL GUIDE "
        "(communication policy, not scientific evidence):\n" + snapshot["markdown"]
    )
