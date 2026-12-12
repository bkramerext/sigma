"""Private, explicitly provisioned execution budget and Vertex proof trust boundary.

No grants, signing keys, quotas, or provider activation are supplied by default.
A signed observation authenticates a reviewed independent verifier's report;
it is not itself a Google IAM/catalog/countTokens permission check.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from sigma import cloud_research, projects, provider_ordinary_budget
from sigma.inference_adapter import CredentialLease, InferenceBinding, WireAdmission
from sigma.provider_lifecycle import BrowserAuthority
from sigma.provider_personal_evidence import VerifiedPersonalBoundSource
from sigma.provider_project_fence import execution_locator
from sigma.provider_registration import ExecutionBudget, ProviderRegistration
from sigma.provider_routing import CatalogScope
from sigma.provider_vertex_evidence import VertexEntitlement
from sigma.provider_workspace_operations import (
    WorkspaceKind,
    WorkspaceOperation,
    verified_workspace,
)

OrdinaryExecutionBudgetPolicy = provider_ordinary_budget.OrdinaryExecutionBudgetPolicy

_OPERATIONS = frozenset({"research", "paper", "proposal", "score", "eli5", "preview", "agentic"})


@dataclass(frozen=True)
class ExecutionGrant:
    owner: str
    project_id: str
    locator: str
    operation: str
    budget: ExecutionBudget

    def __post_init__(self) -> None:
        b = self.budget
        if (
            not all((self.owner, self.project_id, self.locator))
            or self.operation not in _OPERATIONS
            or type(b.call_limit) is not int
            or b.call_limit < 1
            or type(b.token_limit) is not int
            or b.token_limit < 1
            or b.cost_scope not in ("metered", "all_provider")
            or not isinstance(b.cost_limit, Decimal)
            or not b.cost_limit.is_finite()
            or b.cost_limit <= 0
            or b.limits.output_tokens > b.token_limit
        ):
            raise ValueError("Invalid explicit execution grant.")


class ExplicitBudgetPolicy:
    """One immutable trusted grant per exact actor/project/locator/operation."""

    def __init__(self, grants: tuple[ExecutionGrant, ...]) -> None:
        keys = [(g.owner, g.project_id, g.locator, g.operation) for g in grants]
        if not grants or len(set(keys)) != len(keys):
            raise ValueError("Missing or ambiguous execution grants.")
        self._grants = tuple(grants)

    async def __call__(
        self,
        browser: BrowserAuthority,
        project_id: str,
        path: str,
        operation: str,
        operation_id: str,
    ) -> ExecutionBudget:
        if not operation_id or projects.inspect_project(path).project.id != project_id:
            raise projects.ProjectError("Registered operation identity changed.")
        locator = execution_locator(browser, path)
        operation = "research" if operation in ("start", "resume") else operation
        for grant in self._grants:
            if (grant.owner, grant.project_id, grant.locator, grant.operation) == (
                browser.owner,
                project_id,
                locator,
                operation,
            ):
                return grant.budget
        raise projects.ProjectError("No approved execution funding grant.")


@dataclass(frozen=True)
class WorkspaceExecutionGrant:
    """An operator-provisioned standalone grant, never a project grant."""

    owner: str
    workspace_id: str
    kind: WorkspaceKind
    budget: ExecutionBudget

    def __post_init__(self) -> None:
        from sigma.provider_workspace_operations import workspace_scope_key

        workspace_scope_key(self.workspace_id)
        b = self.budget
        if (
            not self.owner
            or self.kind not in ("chat_turn", "chat_supervisor", "lean_analysis")
            or type(b.call_limit) is not int
            or b.call_limit != 1
            or type(b.token_limit) is not int
            or b.token_limit < 1
            or b.cost_scope not in ("metered", "all_provider")
            or not isinstance(b.cost_limit, Decimal)
            or not b.cost_limit.is_finite()
            or b.cost_limit <= 0
            or b.limits.output_tokens > b.token_limit
        ):
            raise ValueError("Invalid explicit workspace grant.")


class ExplicitWorkspaceBudgetPolicy:
    def __init__(self, grants: tuple[WorkspaceExecutionGrant, ...]) -> None:
        keys = [(g.owner, g.workspace_id, g.kind) for g in grants]
        if not grants or len(set(keys)) != len(keys):
            raise ValueError("Missing or ambiguous workspace grants.")
        self._grants = tuple(grants)

    async def __call__(
        self, browser: BrowserAuthority, operation: WorkspaceOperation
    ) -> ExecutionBudget:
        workspace = verified_workspace(browser)
        if workspace.workspace_id != operation.workspace_id:
            raise projects.ProjectError("Workspace grant identity changed.")
        for grant in self._grants:
            if (grant.owner, grant.workspace_id, grant.kind) == (
                browser.owner,
                operation.workspace_id,
                operation.kind,
            ):
                return grant.budget
        raise projects.ProjectError("No approved workspace execution grant.")


def require_explicit_quota_configuration() -> None:
    """Production bootstrap must not inherit local/default spend or token caps."""
    for name, maximum in (
        ("SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD", cloud_research.MAX_GLOBAL_SPEND_USD),
        ("SIGMA_CLOUD_USER_SPEND_CEILING_USD", cloud_research.MAX_USER_SPEND_USD),
    ):
        raw = os.environ.get(name, "").strip()
        try:
            value = Decimal(raw)
        except ArithmeticError:
            raise ValueError("Explicit sponsored quota configuration required.") from None
        if not value.is_finite() or not Decimal("0.01") <= value <= maximum:
            raise ValueError("Explicit sponsored quota configuration required.")
    raw_tokens = os.environ.get("SIGMA_CLOUD_USER_TOKEN_BUDGET", "").strip()
    if not raw_tokens.isascii() or not raw_tokens.isdecimal() or int(raw_tokens) < 1:
        raise ValueError("Explicit token quota required.")
    if os.environ.get("SIGMA_CLOUD_GLOBAL_SPEND_WINDOW") not in ("cumulative", "calendar_month"):
        raise ValueError("Explicit global spend window required.")


@dataclass(frozen=True)
class VertexGrantObservation:
    """Report from an independently approved generation-access verifier.

    The report must attest an actual successful generation on the exact
    Google credential generation/project/location/model, not just permissions
    or model discovery. No tokens, prompts, or provider secrets are included.
    """

    owner: str
    project: str
    connection_id: str
    inference_principal: str
    billing_project: str
    location: str
    authorization_generation: str
    model: str
    effort: str
    observed_at: int
    expires_at: int
    evidence_id: str
    verification: str

    def canonical(self) -> bytes:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode()

    def matches(self, binding: InferenceBinding) -> bool:
        return (
            binding.family == "vertex"
            and binding.kind == "gemini"
            and binding.funding == "google_project"
            and (
                binding.owner,
                binding.project,
                binding.connection_id,
                binding.inference_principal,
                binding.billing_project,
                binding.location,
                binding.authorization_generation,
                binding.model,
                binding.effort,
            )
            == (
                self.owner,
                self.project,
                self.connection_id,
                self.inference_principal,
                self.billing_project,
                self.location,
                self.authorization_generation,
                self.model,
                self.effort,
            )
        )


@dataclass(frozen=True)
class SignedVertexObservation:
    observation: VertexGrantObservation
    signature: str


class VerifiedVertexGrantSource:
    """Authenticate current external proof using a separately provisioned key.

    The operator must approve the issuer, verification procedure and key.
    SIGMA neither performs a live generation probe nor self-issues evidence.
    A signature alone does not establish that an issuer is trustworthy.
    """

    def __init__(
        self,
        *,
        verifier_key: bytes,
        observations: tuple[SignedVertexObservation, ...],
        clock: Callable[[], int] = lambda: int(time.time()),
    ) -> None:
        if type(verifier_key) is not bytes or len(verifier_key) < 32:
            raise ValueError("Approved Vertex verifier key required.")
        self._key = verifier_key
        self._observations = tuple(observations)
        self._clock = clock

    def _verified(self, signed: SignedVertexObservation, now: int) -> bool:
        observation = signed.observation
        expected = hmac.new(self._key, observation.canonical(), hashlib.sha256).hexdigest()
        return (
            hmac.compare_digest(expected, signed.signature)
            and observation.verification == "successful_generation"
            and bool(observation.evidence_id)
            and type(observation.observed_at) is int
            and type(observation.expires_at) is int
            and 0 <= observation.observed_at <= now < observation.expires_at
            and observation.expires_at - observation.observed_at <= 300
        )

    def verifies_scope(self, scope: CatalogScope, project_id: str | None = None) -> bool:
        """Global preference metadata or an exact project execution preflight."""
        if scope.family != "vertex":
            return False
        now = self._clock()
        projects: set[str] = set()
        for signed in self._observations:
            o = signed.observation
            if (
                self._verified(signed, now)
                and (project_id is None or project_id == o.project)
                and (
                    o.owner,
                    o.connection_id,
                    o.inference_principal,
                    o.billing_project,
                    o.location,
                    o.authorization_generation,
                    o.model,
                    o.effort,
                )
                == (
                    scope.owner,
                    scope.connection_id,
                    scope.inference_principal,
                    scope.billing_project,
                    scope.location,
                    scope.authorization_generation,
                    "gemini-3.5-flash",
                    "high",
                )
            ):
                if o.project in projects:
                    return False
                projects.add(o.project)
        return bool(projects)

    async def __call__(self, wire: WireAdmission, lease: CredentialLease) -> VertexEntitlement:
        binding = wire.binding
        if lease.binding != binding:
            raise ValueError("Vertex evidence credential changed.")
        now = self._clock()
        matches = []
        for signed in self._observations:
            observation = signed.observation
            if self._verified(signed, now) and observation.matches(binding):
                matches.append(observation)
        if len(matches) != 1:
            raise ValueError("No unique current verified Vertex generation observation.")
        observation = matches[0]
        return VertexEntitlement(binding, observation.observed_at, observation.expires_at)


@dataclass(frozen=True)
class ReleaseComponents:
    """Detached composition only; callers must pass the separate release gate."""

    registration: ProviderRegistration
    budget_policy: ExplicitBudgetPolicy
    workspace_budget_policy: ExplicitWorkspaceBudgetPolicy | None = None


def prepare_release_components(
    state_directory: Path,
    *,
    grants: tuple[ExecutionGrant, ...],
    workspace_grants: tuple[WorkspaceExecutionGrant, ...] = (),
    vertex_source: VerifiedVertexGrantSource | None = None,
    personal_source: VerifiedPersonalBoundSource | None = None,
) -> ReleaseComponents:
    require_explicit_quota_configuration()
    budget_policy = ExplicitBudgetPolicy(grants)
    return ReleaseComponents(
        ProviderRegistration(
            state_directory,
            vertex_source=vertex_source,
            vertex_scope_verifier=vertex_source.verifies_scope if vertex_source else None,
            personal_source=personal_source,
        ),
        budget_policy,
        ExplicitWorkspaceBudgetPolicy(workspace_grants) if workspace_grants else None,
    )
