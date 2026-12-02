"""Lossless removal of insignificant JSON whitespace, not string content."""

from __future__ import annotations

import json
import re
from typing import Any

# JSON permits exactly these four whitespace characters. Match quoted strings
# first, including escaped quotes, so whitespace inside strings is untouched.
_LEXICAL = re.compile(r'"(?:[^"\\]|\\.)*"|[ \t\r\n]+')


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON member")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ValueError("Nonfinite JSON number")


def _typed_decode(value: str) -> Any:
    # Numeric lexemes are tagged, not converted to binary floats. A JSON list
    # cannot compare equal to a tuple, and booleans cannot equal tagged numbers.
    return json.loads(
        value,
        object_pairs_hook=_unique_object,
        parse_int=lambda text: ("integer", text),
        parse_float=lambda text: ("decimal", text),
        parse_constant=_reject_constant,
    )


def encode(original: str) -> str:
    """Return verified compact JSON; reject invalid or ambiguous input."""
    before = _typed_decode(original)
    encoded = _LEXICAL.sub(lambda match: match[0] if match[0].startswith('"') else "", original)
    if _typed_decode(encoded) != before:
        raise ValueError("Compact JSON round-trip mismatch")
    return encoded
