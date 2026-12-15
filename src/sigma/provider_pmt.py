"""Semantic, portable PMT metadata. Never credential or dispatch authority."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from sigma.reasoning_modes import ReasoningMode

if TYPE_CHECKING:
    from sigma.inference_adapter import InferenceBinding

PMTSlot = Literal["primary", "secondary"]


@dataclass(frozen=True)
class PMT:
    """Provider family, model and thinking IDs, with orthogonal sponsorship."""

    provider: str
    model: str
    thinking: str
    sponsored: bool = False
    reasoning_mode: ReasoningMode = "standard"


def role_slot(role: str) -> PMTSlot:
    # Brainstorm reuses the investigator/skeptic dispatch roles.
    return "secondary" if role in {"skeptic", "supervisor"} else "primary"


def pmt_for_binding(binding: InferenceBinding) -> PMT:
    return PMT(
        binding.family,
        binding.model,
        binding.effort,
        binding.funding == "sponsored",
        binding.reasoning_mode,
    )


def format_pmt(pmt: PMT) -> str | None:
    """Use reviewed display names; never infer missing historical metadata."""
    from sigma.model_catalog import CATALOG

    if pmt.provider == "openai":
        provider = "ChatGPT"
        entry = CATALOG.get(pmt.model)
        if entry is None:
            return None
        model = str(entry["label"]).split(" · ", 1)[0]
    elif pmt.provider == "vertex":
        from sigma.provider_vertex_models import VERTEX_MODELS

        provider = "Gemini"
        vertex = VERTEX_MODELS.get(pmt.model)
        if vertex is None:
            return None
        model = vertex.label.removeprefix("Gemini ").removeprefix("4 ")
    else:
        return None
    thinking = {
        "minimal": "Minimal",
        "low": "Low",
        "medium": "Medium",
        "high": "High",
        "xhigh": "XHigh",
    }.get(pmt.thinking)
    if thinking is None:
        return None
    suffix = ":Pro" if pmt.reasoning_mode == "pro" else ""
    return f"{provider}:{model}:{thinking}{suffix}"
