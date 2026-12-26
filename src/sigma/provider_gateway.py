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
        ):
            raise ValueError("Invalid gateway provider registration.")
        models = tuple(row.model for row in self.tariffs.candidates)
        if (
            len(set(models)) != len(models)
            or self.default_candidate_model not in models
            or next(
                row.effort
                for row in self.tariffs.candidates
                if row.model == self.default_candidate_model
            )
            != self.effort
            or self.model in models
            or any(
                row.tariff.cache_write_input_rate is None
                or any(band.cache_write_input_rate is None for band in row.tariff.context_bands)
                for row in self.tariffs.candidates
            )
        ):
            raise ValueError("Gateway registration requires one reviewed tariff per candidate.")

    @property
    def candidate_models(self) -> tuple[str, ...]:
        return tuple(row.model for row in self.tariffs.candidates)

    @property
    def candidate_efforts(self) -> tuple[tuple[str, str], ...]:
        return tuple((row.model, row.effort) for row in self.tariffs.candidates)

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
        evidence = ModelEvidence(scope, self.model, True, True, "available", True)
        return ((capability, evidence),)

    @staticmethod
    def catalog_current() -> bool:
        # The immutable registration is versioned by its capability revision;
        # the live credential generation is revalidated by the attempt fence.
        return True

    def _token(
        self, browser: BrowserAuthority, binding: InferenceBinding, value: Mapping[str, Any]
    ) -> str:
        if (
            binding.family != "gateway"
            or binding.kind != "gateway"
            or binding.funding != "api_key"
            or binding.owner != browser.owner
            or binding.connection_id != self.connection_id(browser.owner)
            or binding.inference_principal != self.inference_principal
            or binding.authorization_generation != self.authorization_generation
            or binding.model != self.model
            or binding.effort != self.effort
            or binding.candidate_models != self.candidate_models
            or binding.default_candidate_model != self.default_candidate_model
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
                if policy.tariff != self.registration.tariffs:
                    raise ProjectError("Gateway candidate tariff evidence changed.")
                reserve_intent(wire, claim_id, policy, quota=locked_quota(live, binding))

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        finish_intent(binding, receipt, claim_id)
