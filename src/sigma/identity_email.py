"""Pure email normalization shared by setup and runtime identity validation."""

import re

_EMAIL = re.compile(r"^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$")


def normalize_email(value: str) -> str:
    normalized = value.strip().casefold()
    if len(normalized) > 254 or not _EMAIL.fullmatch(normalized):
        raise ValueError("Enter a valid email address.")
    return normalized


def valid_email(value: str) -> bool:
    try:
        normalize_email(value)
    except ValueError:
        return False
    return True
