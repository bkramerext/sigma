"""Paper-specific bridge to the shared native auxiliary attempt contract.

The job and budget are created by the paper lifecycle/admission boundary. This
module never provisions them, derives limits from preferences, or fabricates a
receipt. It validates the exact authority returned by NativeLegacySelection.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from sigma.projects import ProjectError
from sigma.provider_auxiliary_jobs import AuxiliaryJob
from sigma.provider_registration import ExecutionBudget


class PaperAuxiliaryJob(Protocol):
    job_id: str
    owner: str
    workspace_id: str

    @property
    def project_id(self) -> str: ...

    locator: str
    operation_id: str
    kind: str


class PaperExecutionBudget(Protocol):
    def auxiliary_budget(self) -> tuple[int, int, str, Any]: ...


class NativePaperAuthority(Protocol):
    @property
    def selected(self) -> Any: ...
    @property
    def registration(self) -> Any: ...
    @property
    def project_id(self) -> str: ...
    @property
    def path(self) -> str: ...
    @property
    def execution(self) -> Any: ...

    async def claim_auxiliary_attempt(
        self,
        context: Mapping[str, Any],
        job: AuxiliaryJob,
        budget: ExecutionBudget,
        payload: dict[str, Any],
        output_tokens: int,
    ) -> Any: ...


async def claim_native_paper_attempt(
    authority: NativePaperAuthority,
    context: Mapping[str, Any],
    job: AuxiliaryJob,
    budget: ExecutionBudget,
    payload: dict[str, Any],
    output_tokens: int,
):
    """Claim exactly one native attempt on the already-admitted paper job."""
    selected = authority.selected
    if (
        job.kind != "paper"
        or job.project_id != authority.project_id
        or getattr(authority.execution, "kind", None) != "paper"
        or getattr(authority.execution, "run_id", None) != job.operation_id
        or job.locator != authority.path
        or not job.operation_id
        or not job.job_id
        or not job.owner
        or not job.workspace_id
        or payload.get("model") != selected.model
        or payload.get("reasoning") != {"effort": selected.effort}
        or payload.get("stream") is not True
        or "max_output_tokens" in payload
        or type(output_tokens) is not int
        or not 1 <= output_tokens <= 20_000
    ):
        raise ProjectError("Managed native paper auxiliary authority changed.")

    claim = getattr(authority, "claim_auxiliary_attempt", None)
    if not callable(claim):
        raise ProjectError("Managed native paper auxiliary claim is unavailable.")

    attempt = await authority.claim_auxiliary_attempt(context, job, budget, payload, output_tokens)
    expected_funding = authority.registration.funding_for(selected)
    if (
        getattr(attempt, "job_id", None) != job.job_id
        or not getattr(attempt, "call_id", None)
        or getattr(attempt, "native_auxiliary_claim", None) is None
        or getattr(attempt, "native_funding", None) != expected_funding
        or getattr(attempt, "dispatched", None) is not False
        or getattr(attempt, "settled", None) is not False
    ):
        raise ProjectError("Managed native paper auxiliary receipt authority is invalid.")
    return attempt
