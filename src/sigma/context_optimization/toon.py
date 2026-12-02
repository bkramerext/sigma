"""Optional official TOON adapter; only verified candidate blocks are returned."""

from __future__ import annotations

import json
from importlib import import_module
from typing import Any

SUPPORTED_VERSION = "1.2.0"


def codec() -> Any:
    """Import only when the experimental candidate is explicitly requested."""
    module = import_module("toon_format")
    if module.__version__ != SUPPORTED_VERSION:
        raise ValueError("Unsupported TOON candidate version")
    return module


def _typed_signature(value: Any) -> str:
    # JSON canonicalization distinguishes bool/int/float, preserves list
    # order and string values, and rejects nonfinite numbers.
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def eligible(value: Any) -> bool:
    """Only repeated uniform primitive-valued records; irregular data stays JSON."""
    if not isinstance(value, list) or len(value) < 2:
        return False
    first = value[0]
    if not isinstance(first, dict) or not first:
        return False
    keys = set(first)
    return all(
        isinstance(row, dict)
        and set(row) == keys
        and all(type(item) in (str, int, float, bool, type(None)) for item in row.values())
        for row in value
    )


def encode_block(key: str, value: Any, module: Any) -> str:
    """Encode a named record array and verify the actual third-party decoder."""
    if not eligible(value):
        raise ValueError("Not a uniform primitive record collection")
    original = {key: value}
    encoded = module.dumps(original)
    if not isinstance(encoded, str):
        raise ValueError("TOON encoder did not return text")
    decoded = module.loads(encoded, strict=True)
    if _typed_signature(decoded) != _typed_signature(original):
        raise ValueError("TOON typed round-trip mismatch")
    return encoded
