"""Offline experiment-arm validation for the existing paired architecture.

No execution, environment mutation, provider call or second scientific evaluator.
Use rq_benchmarks.freeze for immutable manifest identity. Stage-0 review packets
remain unchanged; these profiles are a separate experiment configuration layer.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from sigma import rq_benchmarks
from sigma.research_adaptive_iteration import POLICY_VERSION
from sigma.research_adaptive_schedule import VERSION as SCHEDULE_VERSION
from sigma.research_curation_requests import RequestPolicy
from sigma.research_iteration import CONTRACT_VERSION, LEGACY_VERSION
from sigma.research_obligation_attention import DEFAULT_ACTIVE_LIMIT
from sigma.research_targeted_context import TARGETED_CONTEXT_VERSION

VERSION = "rq-architecture-profiles-v1"
# Historic v1 arm identities must survive introduction of a new policy version.
ATTENTION_VERSION = "attention-v1"


@dataclass(frozen=True, slots=True)
class Profile:
    iteration: bool = False
    attention: bool = False
    targeted: bool = False
    schedule: bool = False
    auxiliary: bool = False
    attention_v2: bool = False

    def __post_init__(self) -> None:
        if any(type(value) is not bool for value in asdict(self).values()):
            raise ValueError("Profile flags must be boolean")
        if (self.schedule and not self.iteration) or (
            (self.auxiliary or self.attention_v2) and not self.attention
        ):
            raise ValueError("Profile dependency missing")

    def environment(self) -> dict[str, str]:
        policy = RequestPolicy(enabled=self.auxiliary)
        return {
            "SIGMA_RESEARCH_ITERATION_CONTRACT": CONTRACT_VERSION,
            "SIGMA_RESEARCH_ITERATION_POLICY": (
                POLICY_VERSION if self.iteration else LEGACY_VERSION
            ),
            "SIGMA_OBLIGATION_ATTENTION": (
                self.attention_version() if self.attention else LEGACY_VERSION
            ),
            "SIGMA_OBLIGATION_ATTENTION_LIMIT": str(DEFAULT_ACTIVE_LIMIT),
            "SIGMA_RESEARCH_CONTEXT_POLICY": (
                TARGETED_CONTEXT_VERSION if self.targeted else LEGACY_VERSION
            ),
            "SIGMA_RESEARCH_SCHEDULE_POLICY": (
                SCHEDULE_VERSION if self.schedule else LEGACY_VERSION
            ),
            "SIGMA_OBLIGATION_MODEL_CURATION": str(self.auxiliary).lower(),
            "SIGMA_OBLIGATION_CURATION_MODEL": "gpt-6-luna",
            "SIGMA_OBLIGATION_CURATION_EFFORT": "low",
            **{
                "SIGMA_CURATION_" + key.upper(): str(value)
                for key, value in asdict(policy).items()
                if key != "enabled"
            },
        }

    def experiment_environment(self) -> dict[str, str]:
        """Pin adaptive thresholds without changing historic arm digests."""
        return {
            **self.environment(),
            "SIGMA_RESEARCH_ITERATION_CANDIDATE_LIMIT": "6",
            "SIGMA_RESEARCH_ITERATION_REPEAT_LIMIT": "1",
        }

    def attention_version(self) -> str:
        return "attention-v2" if self.attention_v2 else ATTENTION_VERSION

    def verify_saved(self, record: dict[str, Any]) -> None:
        """Reject a saved run whose frozen policy differs from its declared arm."""
        expected = {
            "iteration_contract_version": CONTRACT_VERSION,
            "iteration_policy_version": POLICY_VERSION if self.iteration else None,
            "targeted_context_version": TARGETED_CONTEXT_VERSION if self.targeted else None,
            "adaptive_schedule_version": SCHEDULE_VERSION if self.schedule else None,
        }
        if any(record.get(key) != value for key, value in expected.items()):
            raise ValueError("Saved research policy differs from declared arm")
        attention = record.get("obligation_attention")
        if not self.attention:
            if attention is not None:
                raise ValueError("Unexpected obligation attention treatment")
            return
        if not isinstance(attention, dict) or any(
            attention.get(key) != value
            for key, value in {
                "version": self.attention_version(),
                "active_limit": DEFAULT_ACTIVE_LIMIT,
                "model_curation_enabled": self.auxiliary,
                "request_policy": asdict(RequestPolicy(enabled=self.auxiliary)),
                "model": "gpt-6-luna",
                "effort": "low",
            }.items()
        ):
            raise ValueError("Saved attention policy differs from declared arm")


def profiles() -> dict[str, Profile]:
    return {
        "paired_control": Profile(),
        "iteration": Profile(iteration=True),
        "attention": Profile(attention=True),
        "targeted": Profile(targeted=True),
        "iteration_schedule": Profile(iteration=True, schedule=True),
        "combined_deterministic": Profile(True, True, True, True),
        "combined_auxiliary": Profile(True, True, True, True, True),
        "attention_v2": Profile(attention=True, attention_v2=True),
        "combined_deterministic_v2": Profile(True, True, True, True, attention_v2=True),
        "combined_auxiliary_v2": Profile(True, True, True, True, True, attention_v2=True),
    }


def freeze_arm(name: str, controls: dict[str, Any]) -> dict[str, Any]:
    """Bind a declared arm to common controls, without starting a run.

    Controls are caller-supplied frozen experiment inputs, not evidence that
    these inputs or the recorded resource budget were actually enforced.
    """
    required = {
        "starting_sha256",
        "source_snapshot_sha256",
        "access_sha256",
        "strategy_ids",
        "model",
        "effort",
        "hard_budget",
        "review_rubric",
    }
    if set(controls) != required or name not in profiles():
        raise ValueError("Invalid architecture experiment manifest")
    for key in ("starting_sha256", "source_snapshot_sha256", "access_sha256"):
        digest = controls[key]
        if (
            not isinstance(digest, str)
            or len(digest) != 64
            or any(ch not in "0123456789abcdef" for ch in digest)
        ):
            raise ValueError("Invalid frozen input digest")
    strategies = controls["strategy_ids"]
    if (
        not isinstance(strategies, list)
        or not 1 <= len(strategies) <= 12
        or any(not isinstance(item, str) or not item for item in strategies)
        or len(set(strategies)) != len(strategies)
        or controls["review_rubric"] != rq_benchmarks.RUBRIC_VERSION
    ):
        raise ValueError("Invalid frozen strategies or review rubric")
    budget = controls["hard_budget"]
    if not isinstance(budget, dict) or set(budget) != {"calls", "input_tokens", "cost_microusd"}:
        raise ValueError("Missing matched hard budget")
    if any(type(value) is not int or value < 1 for value in budget.values()):
        raise ValueError("Invalid matched hard budget")
    if any(not isinstance(controls[key], str) or not controls[key] for key in ("model", "effort")):
        raise ValueError("Invalid frozen model configuration")
    from copy import deepcopy

    body = {
        "version": VERSION,
        "arm": name,
        "controls": deepcopy(controls),
        "environment": profiles()[name].environment(),
    }
    return {**body, "sha256": rq_benchmarks.freeze(body)}


def validate_matched(left: dict[str, Any], right: dict[str, Any]) -> None:
    for arm in (left, right):
        if freeze_arm(arm["arm"], arm["controls"]) != arm:
            raise ValueError("Changed or invalid frozen arm")
    if left["controls"] != right["controls"] or left["arm"] == right["arm"]:
        raise ValueError("Experiment arms are not matched distinct configurations")
