"""Optional local token estimates; never provider usage or a byte conversion."""

from __future__ import annotations

from functools import lru_cache
from importlib import import_module

from sigma.context_optimization import TokenCounter

PINNED_VERSION = "0.14.0"
PROXY_IDENTITY = "tiktoken/0.14.0/o200k_base/proxy"


@lru_cache(maxsize=4)
def counter_for_model(model: str) -> TokenCounter | None:
    """Use the reviewed o200k proxy for the three currently unmapped GPT-6 IDs.

    The package may fetch its public vocabulary on first initialization; no
    research context is sent to any service. Failure means unknown estimates.
    """
    if model not in ("gpt-6.1-sol", "gpt-6-luna", "gpt-6-astra"):
        return None
    try:
        module = import_module("tiktoken")
        if module.__version__ != PINNED_VERSION:
            return None
        encoding = module.get_encoding("o200k_base")
        return TokenCounter(PROXY_IDENTITY, lambda text: len(encoding.encode_ordinary(text)))
    except Exception:
        return None
