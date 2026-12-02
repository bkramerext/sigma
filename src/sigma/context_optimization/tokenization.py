"""Optional local token estimates; never provider usage or a byte conversion."""

from __future__ import annotations

import base64
import hashlib
import os
import tempfile
from functools import lru_cache
from importlib import import_module
from pathlib import Path

from sigma.context_optimization import TokenCounter

PINNED_VERSION = "0.14.0"
PROXY_IDENTITY = "tiktoken/0.14.0/o200k_base/proxy"
VOCAB_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
VOCAB_SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
# Match the pinned upstream o200k_base vocabulary and split expression.
_PATTERN = "|".join(
    (
        r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]*[\p{Ll}\p{Lm}\p{Lo}\p{M}]+(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
        r"[^\r\n\p{L}\p{N}]?[\p{Lu}\p{Lt}\p{Lm}\p{Lo}\p{M}]+[\p{Ll}\p{Lm}\p{Lo}\p{M}]*(?i:'s|'t|'re|'ve|'m|'ll|'d)?",
        r"\p{N}{1,3}",
        r" ?[^\s\p{L}\p{N}]+[\r\n/]*",
        r"\s*[\r\n]+",
        r"\s+(?!\S)",
        r"\s+",
    )
)


def _vocab_path() -> Path:
    directory = os.environ.get(
        "TIKTOKEN_CACHE_DIR",
        os.environ.get("DATA_GYM_CACHE_DIR", str(Path(tempfile.gettempdir()) / "data-gym-cache")),
    )
    if not directory:
        raise ValueError("Offline vocabulary cache disabled")
    return Path(directory) / hashlib.sha1(VOCAB_URL.encode(), usedforsecurity=False).hexdigest()


@lru_cache(maxsize=1)
def _local_counter() -> TokenCounter:
    # Read the verified bytes directly: get_encoding may otherwise fetch on a
    # cold or corrupt cache. Cache successes only, so repair is retryable.
    module = import_module("tiktoken")
    if module.__version__ != PINNED_VERSION:
        raise ValueError("Unreviewed tokenizer version")
    with _vocab_path().open("rb") as source:
        raw = source.read(4_000_001)
    if len(raw) > 4_000_000 or hashlib.sha256(raw).hexdigest() != VOCAB_SHA256:
        raise ValueError("Invalid offline vocabulary")
    ranks = {
        base64.b64decode(token, validate=True): int(rank)
        for token, rank in (line.split() for line in raw.splitlines() if line)
    }
    encoding = module.Encoding(
        name="sigma-o200k-base",
        pat_str=_PATTERN,
        mergeable_ranks=ranks,
        special_tokens={"<|endoftext|>": 199999, "<|endofprompt|>": 200018},
    )
    return TokenCounter(PROXY_IDENTITY, lambda text: len(encoding.encode_ordinary(text)))


def counter_for_model(model: str) -> TokenCounter | None:
    """Only a pinned, verified local vocabulary is permitted during research."""
    if model not in ("gpt-6.1-sol", "gpt-6-luna", "gpt-6-astra"):
        return None
    try:
        return _local_counter()
    except Exception:  # noqa: BLE001 — optional local tokenizer, never abort research
        return None
