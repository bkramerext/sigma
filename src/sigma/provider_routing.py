"""Pure B4 inventory routing and reviewed model metadata; no provider I/O.

These are credential-free inventory projections, not the trusted B1 dispatch
binding. Only a verified server-side owner may supply inventory rows.
"""

from dataclasses import dataclass
from typing import Literal

from sigma.reasoning_modes import ReasoningMode, available_reasoning_modes

Kind = Literal["chatgpt", "gemini", "chatgpt_sponsored", "gateway"]
Health = Literal["available", "unavailable", "temporarily_throttled"]
Availability = Literal["available", "advertised", "unavailable", "temporarily_throttled"]
_ORDER = ("chatgpt", "gemini", "gateway", "chatgpt_sponsored")


@dataclass(frozen=True)
class ConnectionOption:
    owner: str
    connection_id: str
    kind: Kind
    health: Health
    authorized: bool
    account_label: str | None = None
    project_id: str | None = None
    connection_method: Literal["account", "api_key"] | None = None


@dataclass(frozen=True)
class Selection:
    requested: str | None
    effective: str | None
    reason: str | None


def resolve_selection(
    *,
    owner: str,
    options: tuple[ConnectionOption, ...],
    requested: str | None,
    last_selected: dict[Kind, str],
    sponsor_eligible: bool,
    force_sponsored: bool = False,
) -> Selection:
    """Resolve a NEW operation only; not a retry or resumed admitted attempt."""
    if not owner or len(options) > 64:
        raise ValueError("Invalid connection inventory")
    by_id = {}
    for option in options:
        if (
            option.owner != owner
            or not option.connection_id
            or option.connection_id in by_id
            or option.kind not in _ORDER
            or option.connection_method not in (None, "account", "api_key")
            or (option.connection_method is not None and option.kind not in ("chatgpt", "gateway"))
            or (option.kind == "gateway" and option.connection_method != "api_key")
            or option.health not in ("available", "unavailable", "temporarily_throttled")
        ):
            raise ValueError("Invalid connection inventory")
        by_id[option.connection_id] = option

    def eligible(option: ConnectionOption) -> bool:
        return (
            option.authorized
            and option.health == "available"
            and (option.kind != "chatgpt_sponsored" or sponsor_eligible)
            and (not force_sponsored or option.kind == "chatgpt_sponsored")
        )

    if requested is not None:
        option = by_id.get(requested)
        if option is not None and eligible(option):
            return Selection(requested, requested, None)
        return Selection(requested, None, "explicit_connection_unavailable")
    for kind in _ORDER:
        ids = sorted(
            option.connection_id
            for option in options
            if option.kind == kind and option.connection_method != "api_key" and eligible(option)
        )
        if ids:
            preferred = last_selected.get(kind)
            return Selection(None, preferred if preferred in ids else ids[0], None)
    return Selection(None, None, "no_eligible_connection")


def inventory_dto(
    *,
    owner: str,
    options: tuple[ConnectionOption, ...],
    requested: str | None,
    last_selected: dict[Kind, str],
    revision: str,
    sponsor_eligible: bool,
    force_sponsored: bool = False,
) -> dict:
    """Version-one shape, deliberately without the production activation marker."""
    if not revision:
        raise ValueError("Invalid inventory projection")
    selection = resolve_selection(
        owner=owner,
        options=options,
        requested=requested,
        last_selected=last_selected,
        sponsor_eligible=sponsor_eligible,
        force_sponsored=force_sponsored,
    )
    connections = []
    for option in options:
        available = (
            option.authorized
            and (option.kind != "chatgpt_sponsored" or sponsor_eligible)
            and (not force_sponsored or option.kind == "chatgpt_sponsored")
        )
        row = {
            "connection_id": option.connection_id,
            "provider": option.kind,
            "availability": option.health if available else "unavailable",
        }
        if option.connection_method is not None:
            row["connection_method"] = option.connection_method
        if option.account_label is not None:
            row["account_label"] = option.account_label
        if option.kind == "gemini" and option.project_id is not None:
            row["project_id"] = option.project_id
        connections.append(row)
    result = {
        "revision": revision,
        "mode": "auto" if selection.requested is None else "explicit",
        "requested_connection_id": selection.requested,
        "effective_connection_id": selection.effective,
        "connections": connections,
    }
    if selection.reason is not None:
        result["unavailable_reason"] = selection.reason
    return result


@dataclass(frozen=True)
class ReviewedCapability:
    model_id: str
    label: str
    efforts: tuple[tuple[str, str], ...]
    structured_output: bool
    streaming: bool
    relative_cost: str | None = None


@dataclass(frozen=True)
class CatalogScope:
    """Credential-free identity of a reviewed catalog, not a dispatch binding."""

    owner: str
    connection_id: str
    family: str
    inference_principal: str
    billing_project: str | None
    location: str | None
    authorization_generation: str
    capability_revision: str

    def __post_init__(self) -> None:
        if (
            not all(
                isinstance(value, str) and 0 < len(value) <= 512
                for value in (
                    self.owner,
                    self.connection_id,
                    self.inference_principal,
                    self.authorization_generation,
                    self.capability_revision,
                )
            )
            or self.family not in ("openai", "vertex", "gateway")
            or (
                self.family == "vertex"
                and not all(
                    isinstance(value, str) and 0 < len(value) <= 512
                    for value in (self.billing_project, self.location)
                )
            )
            or (
                self.family in ("openai", "gateway")
                and (self.billing_project is not None or self.location is not None)
            )
        ):
            raise ValueError("Invalid catalog scope")


@dataclass(frozen=True)
class ModelEvidence:
    scope: CatalogScope
    model_id: str
    advertised: bool
    access_verified: bool
    health: Health
    admission_eligible: bool = False


def model_availability(
    capability: ReviewedCapability,
    evidence: ModelEvidence,
    *,
    scope: CatalogScope,
    require_streaming: bool,
) -> Availability:
    """Discovery is not an inference probe or a grant of dispatch authority."""
    effort_ids = [key for key, _ in capability.efforts]
    if (
        evidence.scope != scope
        or not capability.model_id
        or capability.model_id != evidence.model_id
        or evidence.health not in ("available", "unavailable", "temporarily_throttled")
        or len(effort_ids) != len(set(effort_ids))
        or any(not key or not label for key, label in capability.efforts)
        or not capability.structured_output
        or (require_streaming and not capability.streaming)
        or not capability.efforts
    ):
        return "unavailable"
    if evidence.health == "temporarily_throttled":
        return "temporarily_throttled"
    if evidence.health == "unavailable":
        return "unavailable"
    if evidence.access_verified or (evidence.admission_eligible and evidence.advertised):
        return "available"
    return "advertised" if evidence.advertised else "unavailable"


def verified_model_modes(
    capability: ReviewedCapability,
    evidence: ModelEvidence,
    *,
    scope: CatalogScope,
    require_streaming: bool,
    transport_mode: str | None,
) -> tuple[ReasoningMode, ...]:
    """Authorize the control from the current reviewed, verified catalog row."""
    if (
        transport_mode not in ("chatgpt", "api_key")
        or model_availability(
            capability, evidence, scope=scope, require_streaming=require_streaming
        )
        != "available"
    ):
        return ()
    return available_reasoning_modes(
        family=scope.family,
        model=capability.model_id,
        transport_mode=transport_mode,
        model_access_verified=evidence.access_verified,
    )


def validate_choice(
    capability: ReviewedCapability,
    evidence: ModelEvidence,
    model_id: str,
    effort: str,
    *,
    scope: CatalogScope,
    require_streaming: bool,
    mode_id: ReasoningMode = "standard",
    transport_mode: str | None = None,
) -> None:
    if (
        model_id != capability.model_id
        or effort not in {identifier for identifier, _ in capability.efforts}
        or model_availability(
            capability, evidence, scope=scope, require_streaming=require_streaming
        )
        != "available"
    ):
        raise ValueError("Selected model or Thinking level is not verified available")
    if mode_id != "standard" and mode_id not in verified_model_modes(
        capability,
        evidence,
        scope=scope,
        require_streaming=require_streaming,
        transport_mode=transport_mode,
    ):
        raise ValueError("Selected reasoning Mode is not verified available")


def catalog_dto(
    *,
    scope: CatalogScope,
    revision: str,
    models: tuple[tuple[ReviewedCapability, ModelEvidence], ...],
    selected_model_id: str | None,
    selected_thinking_id: str | None,
    require_streaming: bool,
    selected_mode_id: ReasoningMode | None = None,
    transport_mode: str | None = None,
    prefer_pro: bool | None = None,
) -> dict:
    """Project reviewed metadata, preserving unavailable historical preferences."""
    if (
        not revision
        or len(models) > 512
        or (selected_model_id is None) != (selected_thinking_id is None)
    ):
        raise ValueError("Invalid catalog projection")
    rows = []
    seen = set()
    for capability, evidence in models:
        ids = [key for key, _ in capability.efforts]
        if (
            not capability.model_id
            or capability.model_id in seen
            or capability.model_id != evidence.model_id
            or evidence.scope != scope
            or len(ids) != len(set(ids))
            or any(not key or not label for key, label in capability.efforts)
            or evidence.health not in ("available", "unavailable", "temporarily_throttled")
        ):
            raise ValueError("Invalid reviewed model metadata")
        seen.add(capability.model_id)
        row = {
            "id": capability.model_id,
            "label": capability.label,
            "efforts": [{"id": key, "label": label} for key, label in capability.efforts],
            "availability": model_availability(
                capability, evidence, scope=scope, require_streaming=require_streaming
            ),
        }
        modes = verified_model_modes(
            capability,
            evidence,
            scope=scope,
            require_streaming=require_streaming,
            transport_mode=transport_mode,
        )
        if modes:
            row["modes"] = [{"id": mode, "label": mode.capitalize()} for mode in modes]
        if evidence.admission_eligible:
            row["admission_eligible"] = True
            row["generation_verified"] = evidence.access_verified
        if capability.relative_cost in ("$", "$$", "$$$"):
            row["relative_cost"] = capability.relative_cost
        rows.append(row)
    result: dict = {
        "connection_id": scope.connection_id,
        "revision": revision,
        "models": rows,
        "selected_model_id": selected_model_id,
        "selected_thinking_id": selected_thinking_id,
    }
    if prefer_pro is not None:
        # A policy is not a physical mode. Resolve only from the exact current
        # verified catalog; never send an unreviewed mode or modify old intent.
        result["prefer_pro"] = prefer_pro
        if selected_model_id is not None:
            result["selected_mode_id"] = (
                "pro"
                if prefer_pro
                and any(
                    row["id"] == selected_model_id
                    and any(mode["id"] == "pro" for mode in row.get("modes", ()))
                    for row in rows
                )
                else "standard"
            )
    elif (
        selected_model_id is not None
        and selected_mode_id is not None
        and any(row["id"] == selected_model_id and row.get("modes") for row in rows)
    ):
        # Keep an unavailable saved Pro visible on a verified Standard-only
        # connection; the UI must require an explicit compatible choice.
        result["selected_mode_id"] = selected_mode_id
    return result
