"""Server-only independently attested bounded Personal generation capability.

No default key, signer, observation producer or production registration.
A successful SSE fixture is not evidence that an upstream enforces its cap.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass

from sigma.inference_adapter import InferenceBinding
from sigma.provider_routing import CatalogScope


@dataclass(frozen=True)
class PersonalBoundObservation:
    owner: str
    project: str
    connection_id: str
    inference_principal: str
    authorization_generation: str
    model: str
    effort: str
    maximum_output_tokens: int
    observed_at: int
    expires_at: int
    evidence_id: str
    verification: str

    def canonical(self) -> bytes:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode()


@dataclass(frozen=True)
class SignedPersonalObservation:
    observation: PersonalBoundObservation
    signature: str


class VerifiedPersonalBoundSource:
    """Authenticate exact, externally reviewed subscription capability evidence.

    The issuer must attest the direct native Responses SSE transport accepts
    and enforces the total output cap including reasoning. Model discovery,
    an OAuth grant, or an ordinary successful short answer are insufficient.
    The operator independently approves the issuer and verification method.
    """

    def __init__(
        self,
        *,
        verifier_key: bytes,
        observations: tuple[SignedPersonalObservation, ...],
        clock: Callable[[], int] = lambda: int(time.time()),
    ) -> None:
        if type(verifier_key) is not bytes or len(verifier_key) < 32:
            raise ValueError("Approved Personal verifier key required.")
        self._key = verifier_key
        self._observations = tuple(observations)
        self._clock = clock

    def _verified(self, signed: SignedPersonalObservation, now: int) -> bool:
        o = signed.observation
        expected = hmac.new(self._key, o.canonical(), hashlib.sha256).hexdigest()
        return (
            hmac.compare_digest(expected, signed.signature)
            and o.verification == "bounded_direct_subscription_generation"
            and bool(o.evidence_id)
            and all(
                isinstance(value, str) and bool(value)
                for value in (
                    o.owner,
                    o.project,
                    o.connection_id,
                    o.inference_principal,
                    o.authorization_generation,
                    o.model,
                    o.effort,
                )
            )
            and type(o.maximum_output_tokens) is int
            and 0 < o.maximum_output_tokens <= 128_000
            and type(now) is int
            and type(o.observed_at) is int
            and type(o.expires_at) is int
            and 0 <= o.observed_at <= now < o.expires_at
            and o.expires_at - o.observed_at <= 300
        )

    def verifies_scope(
        self,
        scope: CatalogScope,
        project_id: str | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> bool:
        """Inventory eligibility only. Exact claim must also verify the cap."""
        if (
            scope.family != "openai"
            or scope.billing_project is not None
            or scope.location is not None
            or not scope.inference_principal.startswith("cloud_personal_chatgpt:")
            or scope.capability_revision != "openai-reviewed-2026-10-23"
        ):
            return False
        now = self._clock()
        matches: set[tuple[str, str, str]] = set()
        for signed in self._observations:
            o = signed.observation
            if (
                self._verified(signed, now)
                and (project_id is None or o.project == project_id)
                and (model is None or o.model == model)
                and (effort is None or o.effort == effort)
                and (
                    o.owner,
                    o.connection_id,
                    o.inference_principal,
                    o.authorization_generation,
                )
                == (
                    scope.owner,
                    scope.connection_id,
                    scope.inference_principal,
                    scope.authorization_generation,
                )
            ):
                identity = (o.project, o.model, o.effort)
                if identity in matches:
                    return False
                matches.add(identity)
        return bool(matches)

    def __call__(self, binding: InferenceBinding, output_tokens: int) -> bool:
        if (
            binding.family != "openai"
            or binding.kind != "chatgpt"
            or binding.funding != "personal"
            or binding.effective_openai_mode() != "chatgpt"
            or not binding.inference_principal.startswith("cloud_personal_chatgpt:")
            or type(output_tokens) is not int
            or output_tokens <= 0
        ):
            return False
        now = self._clock()
        matching = [
            o
            for signed in self._observations
            if self._verified(signed, now)
            and (
                (o := signed.observation).owner,
                o.project,
                o.connection_id,
                o.inference_principal,
                o.authorization_generation,
                o.model,
                o.effort,
            )
            == (
                binding.owner,
                binding.project,
                binding.connection_id,
                binding.inference_principal,
                binding.authorization_generation,
                binding.model,
                binding.effort,
            )
        ]
        return len(matching) == 1 and output_tokens <= matching[0].maximum_output_tokens
