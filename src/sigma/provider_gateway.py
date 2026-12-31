"""Explicit gateway registration and claim authority.

This module has no provider default, discovery network call, UI activation or
credential storage. A server composition must inject both the adapter and an
owner-scoped credential fence. The provider is explicit-only and never an
Auto fallback. Its frozen candidate tariff universe is reserved before send.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable, Mapping
from contextlib import AbstractAsyncContextManager, AbstractContextManager
from dataclasses import dataclass
from typing import Any

from sigma.inference_adapter import (
    AttemptReceipt,
    CredentialLease,
    GatewayResponsesAdapter,
    InferenceBinding,
    WireAdmission,
)
from sigma.projects import ProjectError
from sigma.provider_accounting import CandidateTariffs
from sigma.provider_admission import AdmissionPolicy, finish_intent, reserve_intent
from sigma.provider_inventory import opaque_connection_id
from sigma.provider_lifecycle import BrowserAuthority, FencedRole, locked_quota, role_fence
from sigma.provider_routing import CatalogScope, ConnectionOption, ModelEvidence, ReviewedCapability

GatewayCredentialFence = Callable[
    [BrowserAuthority], AbstractAsyncContextManager[Mapping[str, Any]]
]
GatewayPolicy = Callable[[WireAdmission, Any], AdmissionPolicy]
GatewayProjectFence = Callable[[], AbstractContextManager[None]]
GatewaySelectionFence = Callable[[Any, FencedRole], AbstractContextManager[None]]


@dataclass(frozen=True)
class GatewayProviderRegistration:
    """Trusted, explicit-only gateway configuration supplied by server composition."""

    adapter: GatewayResponsesAdapter
    tariffs: CandidateTariffs
    credential_fence: GatewayCredentialFence
    inference_principal: str
    authorization_generation: str
    default_candidate_model: str
    model: str = "gateway/auto"
    effort: str = "medium"
    label: str = "Gateway"
    named_capabilities: tuple[ReviewedCapability, ...] = ()
    expose_routing_alias: bool = False
    reviewed_input_capacity: int | None = None
    reviewed_input_bound: Callable[[WireAdmission], int] | None = None
    unattested_effort_models: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            not isinstance(self.inference_principal, str)
            or not self.inference_principal.strip()
            or not isinstance(self.authorization_generation, str)
            or not self.authorization_generation.strip()
            or not isinstance(self.model, str)
            or not self.model.strip()
            or not isinstance(self.effort, str)
            or not self.effort.strip()
            or not isinstance(self.label, str)
            or not self.label.strip()
            or not isinstance(self.tariffs, CandidateTariffs)
            or not 1 <= len(self.tariffs.candidates) <= 32
            or type(self.expose_routing_alias) is not bool
            or (
                self.reviewed_input_capacity is not None
                and (
                    type(self.reviewed_input_capacity) is not int
                    or self.reviewed_input_capacity <= 0
                )
            )
            or (not self.expose_routing_alias and self.reviewed_input_capacity is None)
            or (
                self.reviewed_input_bound is not None
                and (
                    self.reviewed_input_capacity is None or not callable(self.reviewed_input_bound)
                )
            )
        ):
            raise ValueError("Invalid gateway provider registration.")
        models = tuple(row.model for row in self.tariffs.candidates)
        identities = {(row.model, row.effort) for row in self.tariffs.candidates}
        if (
            (self.default_candidate_model, self.effort) not in identities
            or self.model in models
            or any(
                row.tariff.cache_write_input_rate is None
                or any(band.cache_write_input_rate is None for band in row.tariff.context_bands)
                for row in self.tariffs.candidates
            )
        ):
            raise ValueError(
                "Gateway registration requires reviewed tariff evidence for every candidate."
            )
        named_ids = [cap.model_id for cap in self.named_capabilities]
        if (
            not isinstance(self.named_capabilities, tuple)
            or len(set(named_ids)) != len(named_ids)
            or (not self.expose_routing_alias and not named_ids)
            or any(
                not cap.label
                or not cap.efforts
                or len({effort for effort, _ in cap.efforts}) != len(cap.efforts)
                or any(
                    not label or (cap.model_id, effort) not in identities
                    for effort, label in cap.efforts
                )
                for cap in self.named_capabilities
            )
        ):
            raise ValueError("Invalid named gateway capability evidence.")
        if (
            not isinstance(self.unattested_effort_models, tuple)
            or len(set(self.unattested_effort_models)) != len(self.unattested_effort_models)
            or any(
                model not in named_ids
                or len({row.tariff for row in self.tariffs.candidates if row.model == model}) != 1
                for model in self.unattested_effort_models
            )
        ):
            raise ValueError("Unattested effort requires an explicitly reviewed invariant tariff.")

    @property
    def candidate_models(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(row.model for row in self.tariffs.candidates))

    @property
    def candidate_efforts(self) -> tuple[tuple[str, str], ...]:
        return tuple((row.model, row.effort) for row in self.tariffs.candidates)

    def allows_choice(self, model: str, effort: str) -> bool:
        if self.expose_routing_alias and (model, effort) == (self.model, self.effort):
            return True
        return any(
            cap.model_id == model
            and cap.structured_output
            and cap.streaming
            and effort in {key for key, _ in cap.efforts}
            for cap in self.named_capabilities
        )

    def tariffs_for(self, model: str, effort: str) -> CandidateTariffs:
        if not self.allows_choice(model, effort):
            raise ProjectError("Registered gateway model or effort changed.")
        if model == self.model:
            return self.tariffs
        return CandidateTariffs(
            self.tariffs.revision,
            tuple(
                row for row in self.tariffs.candidates if (row.model, row.effort) == (model, effort)
            ),
        )

    def input_tokens_bound(self, wire: WireAdmission) -> int:
        """Use the reviewed adapter bound; the byte estimate is fixture-only."""
        capacity = self.reviewed_input_capacity
        if capacity is None:
            return wire.body_bytes + 8192
        bound = self.reviewed_input_bound(wire) if self.reviewed_input_bound else capacity
        if type(bound) is not int or not wire.body_bytes <= bound <= capacity:
            raise ProjectError("Gateway input bound is outside reviewed capacity.")
        return bound

    def connection_id(self, owner: str) -> str:
        return opaque_connection_id(owner, "gateway", self.inference_principal)

    def scope(self, browser: BrowserAuthority) -> CatalogScope:
        return CatalogScope(
            browser.owner,
            self.connection_id(browser.owner),
            "gateway",
            self.inference_principal,
            None,
            None,
            self.authorization_generation,
            self.tariffs.revision,
        )

    def option(self, browser: BrowserAuthority) -> ConnectionOption:
        # The api_key transport class is intentionally skipped by Auto selection.
        return ConnectionOption(
            browser.owner,
            self.connection_id(browser.owner),
            "gateway",
            "available",
            True,
            self.label,
            connection_method="api_key",
        )

    def catalog(self, scope: CatalogScope):
        if scope.family != "gateway" or scope.capability_revision != self.tariffs.revision:
            raise ProjectError("Gateway catalog scope changed.")
        capability = ReviewedCapability(
            self.model,
            self.label,
            ((self.effort, self.effort.capitalize()),),
            True,
            True,
        )
        capabilities = (
            (capability, *self.named_capabilities)
            if self.expose_routing_alias
            else self.named_capabilities
        )
        return tuple(
            (cap, ModelEvidence(scope, cap.model_id, True, True, "available", True))
            for cap in capabilities
        )

    @staticmethod
    def catalog_current() -> bool:
        # The immutable registration is versioned by its capability revision;
        # the live credential generation is revalidated by the attempt fence.
        return True

    def _token(
        self, browser: BrowserAuthority, binding: InferenceBinding, value: Mapping[str, Any]
    ) -> str:
        tariffs = self.tariffs_for(binding.model, binding.effort)
        candidates = tuple(dict.fromkeys(row.model for row in tariffs.candidates))
        default = self.default_candidate_model if binding.model == self.model else binding.model
        if (
            binding.family != "gateway"
            or binding.kind != "gateway"
            or binding.funding != "api_key"
            or binding.owner != browser.owner
            or binding.connection_id != self.connection_id(browser.owner)
            or binding.inference_principal != self.inference_principal
            or binding.authorization_generation != self.authorization_generation
            or binding.candidate_models != candidates
            or binding.default_candidate_model != default
            or value.get("mode") != "gateway"
            or value.get("status") != "connected"
            or value.get("inference_principal") != self.inference_principal
            or value.get("authorization_generation") != self.authorization_generation
        ):
            raise ProjectError("Gateway credential registration changed.")
        token = value.get("token")
        if not isinstance(token, str) or not token:
            raise ProjectError("Gateway credential unavailable.")
        return token


class GatewayAttemptAuthority:
    """Revalidate the exact gateway credential and reserve before physical send."""

    def __init__(
        self,
        browser: BrowserAuthority,
        registration: GatewayProviderRegistration,
        policy: GatewayPolicy,
        *,
        project_fence: GatewayProjectFence,
        selection_fence: GatewaySelectionFence,
    ) -> None:
        self.browser = browser
        self.registration = registration
        self.gateway_adapter = registration.adapter
        self.policy = policy
        self.project_fence = project_fence
        self.selection_fence = selection_fence

    @property
    def gateway_candidate_efforts(self) -> tuple[tuple[str, str], ...]:
        return self.registration.candidate_efforts

    @property
    def gateway_unattested_effort_models(self) -> tuple[str, ...]:
        return self.registration.unattested_effort_models

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        async with self.registration.credential_fence(self.browser) as fresh:
            token = self.registration._token(self.browser, binding, fresh)
            return CredentialLease(
                binding,
                {
                    "mode": "gateway",
                    "status": "connected",
                    "token": token,
                    "inference_principal": self.registration.inference_principal,
                    "authorization_generation": self.registration.authorization_generation,
                },
            )

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        binding = wire.binding
        if lease.binding != binding:
            raise ProjectError("Gateway credential lease changed.")
        async with self.registration.credential_fence(self.browser) as fresh:
            token = self.registration._token(self.browser, binding, fresh)
            prior = lease.credential.get("token")
            if not isinstance(prior, str) or not hmac.compare_digest(token, prior):
                raise ProjectError("Gateway credential rotated before dispatch.")
            with (
                self.project_fence(),
                role_fence(self.browser) as live,
                self.selection_fence(None, live),
            ):
                policy = self.policy(wire, live.principal)
                if policy.tariff != self.registration.tariffs_for(binding.model, binding.effort):
                    raise ProjectError("Gateway candidate tariff evidence changed.")
                if (
                    self.registration.reviewed_input_capacity is not None
                    and policy.input_bound != self.registration.input_tokens_bound(wire)
                ):
                    raise ProjectError("Gateway reviewed input bound changed.")
                reserve_intent(wire, claim_id, policy, quota=locked_quota(live, binding))

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        finish_intent(binding, receipt, claim_id)
