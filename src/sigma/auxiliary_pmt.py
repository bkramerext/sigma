"""Reviewed, task-specific auxiliary PMT derivation; never dispatch authority.

The caller supplies its already-authorized Primary selection and the current
same-connection catalog. Revalidate the resulting pair at actual admission;
this policy does not change preferences, credentials, funding, or budgets.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from sigma.provider_routing import validate_choice

if TYPE_CHECKING:
    from collections.abc import Callable

    from sigma.provider_catalog_cache import CatalogRows
    from sigma.provider_pmt import PMT
    from sigma.provider_routing import CatalogScope


# Exact semantic tasks, not an arbitrary "auxiliary" boolean. Proposal
# previews, scientific review, evidence compilation, scoring and Supervisor
# are not lightweight transformations.
_ELIGIBLE = frozenset({"paper_eli5", "paper_preview_markdown", "text_conversion"})

# Reviewed price tiers from model_catalog.py (OpenAI October 2026) and
# provider_vertex_models.py (Vertex December 2026). Prefer the adjacent
# cheaper reviewed tier, then a reviewed lower tier if available. This is
# not a claim about relative intelligence or actual subscription charges.
# No mapping within equal tiers, and no inferred tiers for future models.
_VERTEX_LOWER = (
    "gemini-3.5-flash",
    "gemini-3.7-flash",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-4-hydrogen",
)
_LOWER_TIERS = {
    "openai": {
        "gpt-6-astra": ("gpt-6.1-sol", "gpt-6-luna"),
        "gpt-6.1-sol": ("gpt-6-luna",),
    },
    "vertex": {
        "gemini-4-argon": ("gemini-4-neon", *_VERTEX_LOWER),
        "gemini-4-carbon": ("gemini-4-neon", *_VERTEX_LOWER),
        "gemini-4-neon": _VERTEX_LOWER,
    },
}


def choose_auxiliary_pair(
    task: str,
    *,
    scope: CatalogScope,
    model: str,
    effort: str,
    models: CatalogRows,
    require_streaming: bool,
    pair_authorized: Callable[[str, str], bool] | None = None,
) -> tuple[str, str]:
    """Choose a lower-tier Medium pair only from the same verified catalog.

    An unavailable original selection must be handled by the caller's normal
    admission path, never rescued by substitution. Unknown tasks, no reviewed
    lower tier, and unavailable candidates retain the configured pair.
    """
    original = (model, effort)
    if task not in _ELIGIBLE:
        return original
    candidates = _LOWER_TIERS.get(scope.family, {}).get(model, ())
    if not candidates:
        return original

    rows = {capability.model_id: (capability, evidence) for capability, evidence in models}
    if len(rows) != len(models) or model not in rows:
        return original
    try:
        validate_choice(
            *rows[model], model, effort, scope=scope, require_streaming=require_streaming
        )
    except ValueError:
        return original

    for candidate in candidates:
        if candidate not in rows or (
            pair_authorized is not None and not pair_authorized(candidate, "medium")
        ):
            continue
        try:
            validate_choice(
                *rows[candidate],
                candidate,
                "medium",
                scope=scope,
                require_streaming=require_streaming,
            )
        except ValueError:
            continue
        return candidate, "medium"
    return original


def derive_auxiliary_pmt(
    pmt: PMT,
    task: str,
    *,
    scope: CatalogScope,
    models: CatalogRows,
    require_streaming: bool,
    pair_authorized: Callable[[str, str], bool] | None = None,
) -> PMT:
    """Preserve the declarative provider and sponsorship metadata."""
    model, thinking = choose_auxiliary_pair(
        task,
        scope=scope,
        model=pmt.model,
        effort=pmt.thinking,
        models=models,
        require_streaming=require_streaming,
        pair_authorized=pair_authorized,
    )
    if (model, thinking) == (pmt.model, pmt.thinking):
        return pmt
    return replace(pmt, model=model, thinking=thinking)
