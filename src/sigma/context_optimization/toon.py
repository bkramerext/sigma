"""Optional official TOON adapter; only verified candidate blocks are returned."""

from __future__ import annotations

import json
import math
from importlib import import_module
from typing import Any

SUPPORTED_VERSION = "1.2.0"


class CodecUnavailable(ValueError):
    """A bounded, non-sensitive reason for optional codec failure."""


def codec() -> Any:
    """Import only when the experimental candidate is explicitly requested."""
    try:
        module = import_module("toon_format")
        if getattr(module, "__version__", None) != SUPPORTED_VERSION:
            raise CodecUnavailable("toon_version_mismatch")
        if not callable(module.dumps) or not callable(module.loads):
            raise CodecUnavailable("toon_initialization_failed")
        return module
    except CodecUnavailable:
        raise
    except ModuleNotFoundError as exc:
        reason = "toon_unavailable" if exc.name == "toon_format" else "toon_initialization_failed"
        raise CodecUnavailable(reason) from exc
    except Exception as exc:
        raise CodecUnavailable("toon_initialization_failed") from exc


def _validate_json_domain(value: Any) -> None:
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str:
                raise ValueError("Non-string JSON object key")
            _validate_json_domain(item)
    elif type(value) is list:
        for item in value:
            _validate_json_domain(item)
    elif type(value) not in (str, int, float, bool, type(None)):
        raise ValueError("Non-JSON value type")
    elif type(value) is float and not math.isfinite(value):
        raise ValueError("Nonfinite JSON number")


def _typed_signature(value: Any) -> str:
    # Reject Python coercions before JSON encoding; the serializer distinguishes
    # bool/int/float, preserves signed floating zero, and rejects nonfinite values.
    _validate_json_domain(value)
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def eligible(value: Any) -> bool:
    """Repeated uniform records, including nested JSON values.

    The official codec chooses its own native tabular or nested representation.
    Actual round-trip and net-benefit gates decide whether a block is used.
    """
    if type(value) is not list or len(value) < 2:
        return False
    first = value[0]
    if type(first) is not dict or not first:
        return False
    keys = set(first)
    if not all(type(row) is dict and set(row) == keys for row in value):
        return False
    try:
        _validate_json_domain(value)
    except (ValueError, RecursionError):
        return False
    return True


def encode_block(key: str, value: Any, module: Any) -> str:
    """Encode a named record array and verify the actual third-party decoder."""
    if not eligible(value):
        raise ValueError("Not a uniform JSON record collection")
    original = {key: value}
    encoded = module.dumps(original)
    if not isinstance(encoded, str):
        raise ValueError("TOON encoder did not return text")
    decoded = module.loads(encoded, strict=True)
    if _typed_signature(decoded) != _typed_signature(original):
        raise ValueError("TOON typed round-trip mismatch")
    return encoded
