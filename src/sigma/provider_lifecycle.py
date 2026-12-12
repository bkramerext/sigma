"""Actual auth-DB and Gemini credential fencing for B4 (not activated).

The verified browser proof is transient server memory; never persisted by
this module. Personal store -> Gemini vault -> project execution -> auth DB ->
settings -> ledger is the claim lock order when both stores are required.
"""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    contextmanager,
    nullcontext,
)
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

from sigma import cloud_auth, cloud_research, cloud_workspaces, gemini_connection, login_sessions
from sigma.inference_adapter import AttemptReceipt, CredentialLease, InferenceBinding, WireAdmission
from sigma.projects import ProjectError
from sigma.provider_admission import AdmissionPolicy, FencedQuota, finish_intent, reserve_intent
from sigma.provider_vertex_preflight import (
    EntitlementSource,
    PreparedVertexEvidence,
    prepare_vertex_evidence,
    prepare_vertex_grant,
)

ProjectFence = Callable[[], AbstractContextManager[None]]
PersonalCompetitionFence = Callable[[], AbstractAsyncContextManager[Callable[[], bool]]]


@dataclass(frozen=True, repr=False)
class BrowserAuthority:
    owner: str
    generation: str
    proof: str = field(repr=False)

    @classmethod
    def verify(cls, raw: str | None) -> BrowserAuthority:
        generation = cloud_auth.verified_provider_session_generation(raw)
        principal = cloud_auth.resolve_session(raw)
        if raw is None or generation is None or principal is None:
            raise ProjectError("Verified provider session required.")
        return cls(principal.subject, generation, raw)


@dataclass(frozen=True)
class FencedRole:
    principal: cloud_auth.Principal
    database: sqlite3.Connection


@contextmanager
def role_fence(authority: BrowserAuthority) -> Iterator[FencedRole]:
    """Serialize admission against actual auth DB logout and role changes."""
    cfg = cloud_auth.config()
    if not cfg.enabled or cfg.error or cfg.database is None:
        raise ProjectError("Provider session authorization unavailable.")
    with cloud_auth._db(cfg) as db:
        db.execute("BEGIN IMMEDIATE")
        row = login_sessions.lookup(db, authority.proof, cloud_auth._now())
        if (
            row is None
            or row["subject"] != authority.owner
            or authority.owner.startswith(("local-admin:", "mock:"))
            or cloud_auth._provider_session_generation(authority.proof) != authority.generation
        ):
            raise ProjectError("Provider session authorization changed.")
        role = cloud_auth._authorization_in_db(db, cfg, row["subject"], row["email"])
        if role not in ("member", "admin"):
            raise ProjectError("Provider authorization revoked.")
        yield FencedRole(cloud_auth.Principal(row["subject"], row["email"], role), db)


def locked_quota(live: FencedRole, binding: InferenceBinding) -> FencedQuota:
    return locked_job_quota(live, binding.owner, binding.funding)


def locked_job_quota(live: FencedRole, owner: str, funding: str) -> FencedQuota:
    """Resolve quota entirely from the already-locked auth DB.

    No auth helper opening another connection or materializing user state.
    Local signed-in users use their private workspace; guest/auto-admin and
    absent workspace paths remain fail-closed pending local authority parity.
    """
    cfg = cloud_auth.config()
    principal = live.principal
    workspace = cloud_workspaces.current()
    if (
        workspace is None
        or workspace.guest
        or workspace.verified_subject != owner
        or principal.subject != owner
        or workspace.email != principal.email
    ):
        raise ProjectError("Verified provider workspace required.")
    eligible = bool(
        cloud_auth._sponsorship_eligibility_in_db(
            live.database, cfg, principal.subject, principal.email, principal.role
        )
    )
    forced = eligible and (
        (not cfg.local and cloud_auth.force_sponsored_mode_enabled())
        or (cfg.local and cloud_auth._local_sponsored_test_mode(cfg))
    )
    if forced and funding != "sponsored":
        raise ProjectError("Sponsored connection required by account policy.")
    if funding == "sponsored" and not eligible:
        raise ProjectError("Sponsored provider is not authorized.")
    unlimited = principal.role == "admin"
    explicit = bool(os.environ.get("SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD", "").strip())
    local_default = cfg.local and eligible and not explicit
    exempt = local_default and not cloud_workspaces.enabled() and unlimited
    global_units = user_units = None
    if funding == "sponsored":
        global_limit = (
            cloud_research.LOCAL_PILOT_MONTHLY_SPEND_USD
            if local_default
            else cloud_research._money_ceiling(
                "SIGMA_CLOUD_GLOBAL_SPEND_CEILING_USD",
                maximum=cloud_research.MAX_GLOBAL_SPEND_USD,
                message="Global sponsored allowance unavailable.",
            )
        )
        if unlimited:
            user_limit = global_limit
        else:
            try:
                default = float(cloud_research._user_spend_ceiling_decimal())
            except cloud_research.CloudResearchUnavailable:
                default = None
            amount = cloud_auth._allowance_in_db(
                live.database, cloud_auth._normalize_email(principal.email), default
            )
            if amount is None:
                raise ProjectError("Sponsored user allowance unavailable.")
            user_limit = Decimal(str(amount))
            if (
                not user_limit.is_finite()
                or not Decimal("0.01") <= user_limit <= cloud_research.MAX_USER_SPEND_USD
            ):
                raise ProjectError("Invalid sponsored user allowance.")
        global_units = cloud_research._ceiling_units(global_limit)
        user_units = cloud_research._ceiling_units(user_limit)
    period = os.environ.get("SIGMA_CLOUD_GLOBAL_SPEND_WINDOW", "").strip().lower()
    if period not in ("", "cumulative", "calendar_month"):
        raise ProjectError("Invalid global spending window.")
    monthly = period == "calendar_month" or (not period and local_default)
    window = (
        datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        if monthly
        else None
    )
    return FencedQuota(
        workspace,
        unlimited,
        exempt,
        global_units,
        user_units,
        cloud_research._positive_int("SIGMA_CLOUD_USER_TOKEN_BUDGET", 2_000_000),
        window,
        explicit or cloud_workspaces.enabled(),
    )


def _matches(binding: InferenceBinding, access: gemini_connection.GeminiAccess) -> bool:
    return (
        binding.family == "vertex"
        and binding.kind == "gemini"
        and binding.funding == "google_project"
        and binding.connection_id == access.connection_id
        and binding.inference_principal == access.account_subject
        and binding.billing_project == access.project_id
        and binding.location == access.location
        and binding.authorization_generation == access.credential_generation
    )


SelectionFence = Callable[
    [gemini_connection.GeminiService | None, FencedRole], AbstractContextManager[None]
]


def reject_personal_competition(live: FencedRole, available: bool) -> None:
    if not available:
        return
    from sigma.provider_inventory import _live_policy

    _, forced = _live_policy(live)
    if not forced:
        raise ProjectError("Saved provider selection changed.")


class GeminiAttemptAuthority:
    """Concrete B1 Gemini lease resolver and dispatch fence.

    The policy factory must prove live project permission, reviewed capability
    and tariff/bounds; it runs inside both lifecycle locks, never performs
    network I/O or re-enters the vault. It is not a browser request field.
    """

    def __init__(
        self,
        browser: BrowserAuthority,
        policy: Callable[
            [WireAdmission, cloud_auth.Principal, PreparedVertexEvidence], AdmissionPolicy
        ],
        *,
        entitlement_source: EntitlementSource | None,
        bounded_vertex_admission: bool = False,
        project_fence: ProjectFence = nullcontext,
        preference_fence: ProjectFence = nullcontext,
        selection_fence: SelectionFence | None = None,
        personal_competition: PersonalCompetitionFence | None = None,
    ) -> None:
        self._browser = browser
        self._policy = policy
        if bounded_vertex_admission and entitlement_source is not None:
            raise ValueError("Ambiguous Vertex admission mode.")
        self._entitlement_source = entitlement_source
        self._bounded_vertex_admission = bounded_vertex_admission
        self._project_fence = project_fence
        self._preference_fence = preference_fence
        self._selection_fence = selection_fence
        self._personal_competition = personal_competition

    def _principal(self, binding: InferenceBinding) -> cloud_auth.Principal:
        verified = BrowserAuthority.verify(self._browser.proof)
        if (
            verified.owner != self._browser.owner
            or verified.generation != self._browser.generation
            or binding.owner != verified.owner
        ):
            raise ProjectError("Provider session authorization changed.")
        principal = cloud_auth.resolve_session(self._browser.proof)
        if principal is None:
            raise ProjectError("Provider session authorization changed.")
        return principal

    async def resolve(self, binding: InferenceBinding) -> CredentialLease:
        principal = self._principal(binding)
        async with gemini_connection.service_for_verified_principal(
            principal, browser_binding=self._browser.proof
        ) as service:
            access = await service.access(binding.connection_id)
            if not _matches(binding, access):
                raise ProjectError("Gemini credential binding changed.")
            return CredentialLease(
                binding,
                {
                    "access_token": access.access_token,
                    "expires_at": access.expires_at,
                },
            )

    async def before_dispatch(
        self, wire: WireAdmission, lease: CredentialLease, claim_id: str
    ) -> None:
        binding = wire.binding
        if lease.binding != binding:
            raise ProjectError("Provider credential binding changed.")
        principal = self._principal(binding)
        token = lease.credential.get("access_token")
        expires = lease.credential.get("expires_at")
        if (
            not isinstance(token, str)
            or not token
            or not isinstance(expires, int)
            or isinstance(expires, bool)
            or binding.billing_project is None
            or binding.location is None
        ):
            raise ProjectError("Gemini credential lease unavailable.")
        expected = gemini_connection.GeminiAccess(
            connection_id=binding.connection_id,
            credential_generation=binding.authorization_generation,
            account_subject=binding.inference_principal,
            project_id=binding.billing_project,
            location=binding.location,
            access_token=token,
            expires_at=expires,
        )
        if self._bounded_vertex_admission:
            # Current non-generation IAM/project validation, outside claim
            # locks. Do not create a signed successful-generation observation.
            # A valid grant may still face upstream model access or quota denial.
            try:
                async with gemini_connection.service_for_verified_principal(
                    principal, browser_binding=self._browser.proof
                ) as service:
                    current = await service.access(binding.connection_id)
                    if current != expected or not _matches(binding, current):
                        raise ProjectError("Gemini credential binding changed.")
                    validation = await service._validate_project(token, binding.billing_project)
                    if validation.get("iam") != "verified":
                        raise ProjectError("Gemini project authorization unavailable.")
            except gemini_connection.GeminiConnectionError:
                raise ProjectError("Gemini project authorization unavailable.") from None
            prepared = prepare_vertex_grant(wire, lease, now=int(time.time()))
        else:
            prepared = await prepare_vertex_evidence(
                wire, lease, source=self._entitlement_source, clock=lambda: int(time.time())
            )
        # Authorization must be re-fenced after all metadata I/O.
        principal = self._principal(binding)
        async with (
            (
                self._personal_competition()
                if self._personal_competition is not None
                else nullcontext(lambda: False)
            ) as competing_personal,
            gemini_connection.service_for_verified_principal(
                principal, browser_binding=self._browser.proof
            ) as service,
        ):
            with (
                service.dispatch_fence(expected) as fresh,
                self._project_fence(),
                role_fence(self._browser) as live,
                (
                    self._selection_fence(service, live)
                    if self._selection_fence is not None
                    else self._preference_fence()
                ),
            ):
                reject_personal_competition(live, competing_personal())
                if not _matches(binding, fresh):
                    raise ProjectError("Gemini credential binding changed.")
                bounds = prepared.bounds(wire, now=int(time.time()))
                policy = self._policy(wire, live.principal, prepared)
                if (
                    policy.input_bound != bounds.input_tokens
                    or policy.output_bound != bounds.output_tokens
                    or policy.tariff != bounds.tariff
                ):
                    raise ProjectError("Vertex funding bounds changed.")
                if policy.session_generation != self._browser.generation:
                    raise ProjectError("Provider session generation changed.")
                reserve_intent(wire, claim_id, policy, quota=locked_quota(live, binding))

    async def finish(
        self, binding: InferenceBinding, receipt: AttemptReceipt, claim_id: str
    ) -> None:
        # Revocation cannot erase the original payer's durable intent.
        finish_intent(binding, receipt, claim_id)
