"""Bounded administrative curation request and result contracts (#979).

This is a provider-independent adapter contract, not an inference transport.
A caller must separately authorize, reserve, persist, dispatch and settle
each auxiliary request. No model response is a scientific disposition.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from sigma.obligation_lifecycle import OPEN_STATES
from sigma.research_obligation_attention import ATTENTION_V2, ATTENTION_VERSION, project_attention
from sigma.research_obligation_curation import (
    AliasProposal,
    ledger_revision,
    restore_aliases,
    validate_curation,
)

VERSION = "curation-request-v1"
VERSION_V2 = "curation-request-v2"
REGISTERED_TRANSPORT = "registered-auxiliary-v1"


def _request_version(policy_version: str) -> str:
    if policy_version == ATTENTION_VERSION:
        return VERSION
    if policy_version == ATTENTION_V2:
        return VERSION_V2
    raise ValueError("Unknown curation request policy")


INSTRUCTIONS = (
    "Review only the supplied scoped obligations for administrative attention. "
    "Propose grouping only if the propositions have the same scope, assumptions, "
    "dependencies and evidence basis. Prefer consequential feasible requirements; "
    "deprioritize only explicitly nonblocking work. Quote the exact obligation text "
    "and give a reason. Do not solve, close, withdraw, verify or rewrite a scientific "
    "requirement. Uncertain obligations remain distinct. Return the given revision."
)


class AttentionProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    operation: Literal["prioritize", "deprioritize"]
    obligation_id: str = Field(min_length=1, max_length=128)
    exact_text: str = Field(min_length=1, max_length=1600)
    rationale: str = Field(min_length=8, max_length=600)


class AdministrativeResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    base_revision: str = Field(pattern="^[0-9a-f]{64}$")
    groups: list[AliasProposal] = Field(max_length=12)
    attention: list[AttentionProposal] = Field(max_length=24)


@dataclass(frozen=True, slots=True)
class RequestPolicy:
    enabled: bool = False
    maximum_calls: int = 2
    minimum_changed_rows: int = 8
    minimum_cycle_gap: int = 3
    maximum_rows: int = 24
    maximum_payload_bytes: int = 24_000
    output_token_bound: int = 1024

    def __post_init__(self) -> None:
        bounds = (
            (self.maximum_calls, 1, 8),
            (self.minimum_changed_rows, 1, 64),
            (self.minimum_cycle_gap, 1, 32),
            (self.maximum_rows, 2, 64),
            (self.maximum_payload_bytes, 2048, 64_000),
            (self.output_token_bound, 256, 4096),
        )
        if type(self.enabled) is not bool or any(
            type(value) is not int or not lower <= value <= upper for value, lower, upper in bounds
        ):
            raise ValueError("Invalid administrative curation request policy")


def frozen_request_policy() -> dict[str, Any]:
    """Server-owned opt-in policy frozen when the Session is created."""
    defaults = RequestPolicy()
    values = {
        field: int(os.environ.get("SIGMA_CURATION_" + field.upper(), str(value)))
        for field, value in asdict(defaults).items()
        if field != "enabled"
    }
    enabled = os.environ.get("SIGMA_OBLIGATION_MODEL_CURATION", "false").lower() == "true"
    return asdict(RequestPolicy(enabled=enabled, **values))


def _encoded(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_encoded(value)).hexdigest()


def _candidate(row: Mapping[str, Any]) -> dict[str, Any]:
    importance = row.get("importance")
    return {
        "obligation_id": row["obligation_id"],
        "text": row["text"],
        "status": row.get("status"),
        "kind": row.get("kind"),
        "importance": importance.get("level") if isinstance(importance, dict) else None,
        "scope_assumptions": row.get("scope_assumptions", []),
        "depends_on": row.get("depends_on", []),
        "basis_artifact_ids": row.get("basis_artifact_ids", []),
        "basis_step_ids": row.get("basis_step_ids", []),
    }


def _schema() -> dict[str, Any]:
    schema = AdministrativeResult.model_json_schema()

    def normalize(node: Any) -> None:
        if isinstance(node, dict):
            node.pop("default", None)
            properties = node.get("properties")
            if isinstance(properties, dict):
                node["required"] = list(properties)
                node["additionalProperties"] = False
            for value in node.values():
                normalize(value)
        elif isinstance(node, list):
            for value in node:
                normalize(value)

    normalize(schema)
    return schema


def prepare_request(
    ledger: Sequence[Mapping[str, Any]],
    *,
    policy: RequestPolicy,
    strategy_id: str,
    cycle: int,
    objective: str,
    question: str,
    active_limit: int,
    model: str,
    effort: str,
    mode: str,
    attempts: Sequence[Mapping[str, Any]],
    session_id: str = "",
    policy_version: str = ATTENTION_VERSION,
    _registered: bool = False,
) -> dict[str, Any]:
    """Return a bounded plan or a reason to use deterministic attention.

    Prior attempts include reserved/unknown delivery, not just successful calls.
    A stable scientific-candidate fingerprint ignores repeated source-pointer
    churn, whereas the exact ledger revision guards acceptance of any result.
    """
    version = _request_version(policy_version)
    if not policy.enabled:
        return {"status": "fallback", "reason": "disabled"}
    if cycle < 2 or (
        not _registered and (mode not in {"api_key", "chatgpt"} or not model or not effort)
    ):
        return {"status": "fallback", "reason": "unsupported_or_initial_slot"}
    previous = [item for item in attempts if item.get("strategy_id") == strategy_id]
    if len(previous) >= policy.maximum_calls:
        return {"status": "fallback", "reason": "call_limit"}
    if previous and cycle - int(previous[-1]["cycle"]) < policy.minimum_cycle_gap:
        return {"status": "fallback", "reason": "frequency_limit"}
    projection = project_attention(ledger, active_limit=active_limit, policy_version=policy_version)
    protected = {item.obligation_id for item in projection.entries if item.reason == "protected"}
    candidates = [
        _candidate(row)
        for row in ledger
        if row.get("status") in OPEN_STATES
        and row["obligation_id"] not in protected
        and row.get("text_complete") is True
        and isinstance(row.get("text"), str)
        and 0 < len(row["text"]) <= 1600
    ]
    if len(candidates) <= active_limit:
        return {"status": "fallback", "reason": "no_attention_pressure"}
    fingerprints = {row["obligation_id"]: _digest(row) for row in candidates}
    old = previous[-1].get("candidate_fingerprints", {}) if previous else {}
    if not isinstance(old, dict):
        return {"status": "fallback", "reason": "invalid_attempt_history"}
    changed = {
        identifier
        for identifier in fingerprints.keys() | old.keys()
        if fingerprints.get(identifier) != old.get(identifier)
    }
    if len(changed) < policy.minimum_changed_rows:
        return {"status": "fallback", "reason": "insufficient_delta"}
    revision = ledger_revision(ledger)
    # Prefer newly changed rows, then existing pressure. Keep whole notes.
    candidates.sort(key=lambda row: (row["obligation_id"] not in changed, row["obligation_id"]))
    selected: list[dict[str, Any]] = []
    body: dict[str, Any] = {}

    def payload(rows: list[dict[str, Any]]) -> dict[str, Any]:
        input_text = _encoded(
            {
                "base_revision": revision,
                "strategy_id": strategy_id,
                "objective": objective[:2000],
                "current_question": question[:1000],
                "obligations": rows,
            }
        ).decode("utf-8")
        schema = _schema()
        if _registered:
            return {
                "contract": REGISTERED_TRANSPORT,
                "instructions": INSTRUCTIONS,
                "input": input_text,
                "schema": schema,
                "schema_name": "administrative_obligation_curation",
                "output_token_bound": policy.output_token_bound,
            }
        result: dict[str, Any] = {
            "model": model,
            "store": False,
            "reasoning": {"effort": effort},
            "instructions": INSTRUCTIONS,
            "input": input_text,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "administrative_obligation_curation",
                    "strict": True,
                    "schema": schema,
                }
            },
        }
        if mode == "chatgpt":
            result["stream"] = True
        else:
            result["max_output_tokens"] = policy.output_token_bound
        return result

    for row in candidates[: policy.maximum_rows]:
        trial = payload([*selected, row])
        if len(_encoded(trial)) <= policy.maximum_payload_bytes:
            selected.append(row)
            body = trial
    if len(selected) < 2:
        return {"status": "fallback", "reason": "payload_limit"}
    ids = [row["obligation_id"] for row in selected]
    request_id = _digest(
        {
            "version": version,
            "session_id": session_id,
            "strategy_id": strategy_id,
            "cycle": cycle,
            "revision": revision,
            "payload": body,
        }
    )
    return {
        "status": "prepared",
        "version": version,
        "request_id": request_id,
        "session_id": session_id,
        "strategy_id": strategy_id,
        "cycle": cycle,
        "base_revision": revision,
        "candidate_fingerprints": fingerprints,
        "supplied_ids": ids,
        "payload": body,
        "payload_bytes": len(_encoded(body)),
        "requested_output_bound": policy.output_token_bound,
        **(
            {"transport_contract": REGISTERED_TRANSPORT}
            if _registered
            else {"mode": mode, "model": model, "effort": effort}
        ),
    }


def prepare_registered_request(
    ledger: Sequence[Mapping[str, Any]],
    *,
    policy: RequestPolicy,
    strategy_id: str,
    cycle: int,
    objective: str,
    question: str,
    active_limit: int,
    attempts: Sequence[Mapping[str, Any]],
    session_id: str,
    policy_version: str = ATTENTION_VERSION,
) -> dict[str, Any]:
    """Freeze semantic curation only; fresh registered routing supplies wire/model."""
    return prepare_request(
        ledger,
        policy=policy,
        strategy_id=strategy_id,
        cycle=cycle,
        objective=objective,
        question=question,
        active_limit=active_limit,
        model="",
        effort="",
        mode="",
        attempts=attempts,
        session_id=session_id,
        policy_version=policy_version,
        _registered=True,
    )


def validate_result(
    ledger: Sequence[Mapping[str, Any]],
    plan: Mapping[str, Any],
    raw: Mapping[str, Any],
    *,
    active_limit: int,
    policy_version: str = ATTENTION_VERSION,
) -> dict[str, Any]:
    """Atomically accept a grounded administrative delta or reject it in full."""
    version = _request_version(policy_version)
    result = AdministrativeResult.model_validate(raw)
    if (
        plan.get("status") != "prepared"
        or (policy_version == ATTENTION_V2 and plan.get("version") != version)
        or result.base_revision != plan.get("base_revision")
        or result.base_revision != ledger_revision(ledger)
    ):
        raise ValueError("Stale administrative curation result")
    supplied = set(plan["supplied_ids"])
    by_id = {row["obligation_id"]: row for row in ledger}
    if not supplied <= by_id.keys():
        raise ValueError("Unknown supplied obligation")
    projection = project_attention(ledger, active_limit=active_limit, policy_version=policy_version)
    protected = {item.obligation_id for item in projection.entries if item.reason == "protected"}
    grouped = {identifier for group in result.groups for identifier in group.obligation_ids}
    if not grouped <= supplied:
        raise ValueError("Group references an unsupplied obligation")
    checkpoint = validate_curation(
        ledger,
        {
            "base_revision": result.base_revision,
            "operations": [group.model_dump() for group in result.groups],
        },
        policy_version=policy_version,
    )
    seen: set[str] = set()
    attention = []
    for operation in result.attention:
        identifier = operation.obligation_id
        if (
            identifier not in supplied
            or identifier in grouped
            or identifier in protected
            or identifier in seen
        ):
            raise ValueError("Invalid administrative attention target")
        row = by_id[identifier]
        if (
            (policy_version == ATTENTION_V2 and row.get("status") not in OPEN_STATES)
            or row.get("text") != operation.exact_text
            or row.get("text_complete") is not True
        ):
            raise ValueError("Administrative attention proposal lacks exact supplied text")
        importance = row.get("importance")
        if operation.operation == "deprioritize" and not (
            isinstance(importance, dict) and importance.get("level") == "nonblocking_followup"
        ):
            raise ValueError("Deprioritization requires explicit nonblocking qualification")
        seen.add(identifier)
        attention.append(operation.model_dump())
    attention.sort(key=lambda item: item["obligation_id"])
    delta = {
        "version": version,
        "request_id": plan["request_id"],
        "base_revision": result.base_revision,
        "group_checkpoint": checkpoint,
        "attention": attention,
    }
    return {**delta, "operation_id": _digest(delta)}


def restore_delta(
    ledger: Sequence[Mapping[str, Any]],
    attempt: Mapping[str, Any],
    *,
    active_limit: int,
    policy_version: str = ATTENTION_VERSION,
) -> tuple[dict[str, Any], frozenset[str], frozenset[str]]:
    """Restore only a settled, matching and independently validated proposal.

    A persisted response is rechecked against the exact scientific ledger and
    the original bounded input. Neither a stale revision nor a pending or
    unknown dispatch can steer attention.
    """
    version = _request_version(policy_version)
    strict = policy_version == ATTENTION_V2
    if attempt.get("status") != "completed" or (
        strict and attempt.get("attempt_status") != "settled"
    ):
        raise ValueError("Administrative curation did not settle and complete")
    plan = attempt.get("plan")
    raw = attempt.get("response")
    delta = attempt.get("delta")
    if not isinstance(plan, dict) or not isinstance(raw, dict) or not isinstance(delta, dict):
        raise TypeError("Invalid saved administrative curation result")
    if (
        plan.get("version") != version
        or plan.get("request_id") != attempt.get("request_id")
        or (strict and plan.get("strategy_id") != attempt.get("strategy_id"))
        or (strict and plan.get("cycle") != attempt.get("cycle"))
    ):
        raise ValueError("Administrative curation request identity mismatch")
    payload = plan.get("payload")
    if not isinstance(payload, dict):
        raise TypeError("Invalid saved administrative curation payload")
    if plan.get("transport_contract") == REGISTERED_TRANSPORT:
        if (
            set(payload)
            != {"contract", "instructions", "input", "schema", "schema_name", "output_token_bound"}
            or payload.get("contract") != REGISTERED_TRANSPORT
            or payload.get("instructions") != INSTRUCTIONS
            or payload.get("schema") != _schema()
            or payload.get("schema_name") != "administrative_obligation_curation"
            or payload.get("output_token_bound") != plan.get("requested_output_bound")
            or type(payload.get("output_token_bound")) is not int
            or not 256 <= payload["output_token_bound"] <= 4096
        ):
            raise ValueError("Invalid registered administrative curation contract")
    elif "contract" in payload or "transport_contract" in plan:
        raise ValueError("Administrative curation transport contract changed")
    expected = _digest(
        {
            "version": version,
            "strategy_id": plan.get("strategy_id"),
            "cycle": plan.get("cycle"),
            "revision": plan.get("base_revision"),
            "payload": payload,
        }
    )
    if "session_id" in plan:
        expected = _digest(
            {
                "version": version,
                "session_id": plan["session_id"],
                "strategy_id": plan.get("strategy_id"),
                "cycle": plan.get("cycle"),
                "revision": plan.get("base_revision"),
                "payload": payload,
            }
        )
    if expected != plan["request_id"]:
        raise ValueError("Administrative curation payload identity mismatch")
    wire = json.loads(payload["input"])
    if (
        wire.get("base_revision") != plan.get("base_revision")
        or wire.get("strategy_id") != plan.get("strategy_id")
        or [row["obligation_id"] for row in wire["obligations"]] != plan.get("supplied_ids")
    ):
        raise ValueError("Administrative curation supplied identity mismatch")
    by_id = {row["obligation_id"]: row for row in ledger}
    if any(row != _candidate(by_id[row["obligation_id"]]) for row in wire["obligations"]):
        raise ValueError("Administrative curation supplied text mismatch")
    validated = validate_result(
        ledger, plan, raw, active_limit=active_limit, policy_version=policy_version
    )
    if validated != delta:
        raise ValueError("Administrative curation delta integrity mismatch")
    checkpoint = validated["group_checkpoint"]
    restore_aliases(ledger, checkpoint, policy_version=policy_version)
    prioritized = frozenset(
        row["obligation_id"] for row in validated["attention"] if row["operation"] == "prioritize"
    )
    deprioritized = frozenset(
        row["obligation_id"] for row in validated["attention"] if row["operation"] == "deprioritize"
    )
    return checkpoint, prioritized, deprioritized
