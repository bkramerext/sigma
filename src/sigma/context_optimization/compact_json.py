"""Lossless removal of insignificant JSON whitespace, not string content."""

from __future__ import annotations

import json
import re
from itertools import zip_longest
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


# Independent verifier: compare non-whitespace lexical tokens, never select or
# rewrite a wire representation. Strict parsing rules out ambiguous JSON.
_VERIFY_TOKENS = re.compile(r'"(?:[^"\\]|\\.)*"|[^ \t\r\n]')


def verify_equivalent(original: str, prepared: str) -> None:
    """Verify that only insignificant JSON whitespace differs."""
    if original == prepared:
        # Exact fallback also preserves previously accepted legacy input.
        return
    if _typed_decode(original) != _typed_decode(prepared):
        raise ValueError("Compact JSON typed content mismatch")
    before = (match[0] for match in _VERIFY_TOKENS.finditer(original))
    after = (match[0] for match in _VERIFY_TOKENS.finditer(prepared))
    if any(left != right for left, right in zip_longest(before, after)):
        raise ValueError("Compact JSON lexical content mismatch")


def encode(original: str) -> str:
    """Return verified compact JSON; reject invalid or ambiguous input."""
    before = _typed_decode(original)
    encoded = _LEXICAL.sub(lambda match: match[0] if match[0].startswith('"') else "", original)
    if _typed_decode(encoded) != before:
        raise ValueError("Compact JSON round-trip mismatch")
    return encoded
