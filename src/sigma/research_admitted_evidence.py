"""Accepted native-wire evidence for admitted roles; never legacy audit emulation."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import asdict
from decimal import Decimal
from typing import Any, Literal

from sigma import session_supervisor
from sigma.context_optimization import OptimizationConfig
from sigma.context_optimization.admitted import AdmittedInput, valid_proof
from sigma.projects import ProjectError

VERSION = 1
FIELD = "admitted_context_evidence"
_RETRIEVAL_FIELDS = (
    "request_id",
    "dependency_key",
    "condition_fingerprint",
    "dependency_outcome",
    "kind",
    "status",
    "source_digest",
    "passage_ids",
)


def _digest(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def observe_wire(
    body: bytes,
    family: str,
    semantic: Mapping[str, Any],
    attempt_id: str,
    *,
    prepared: AdmittedInput | None = None,
    peer_lineage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project only the exact delivered input, after the credential exclusion check."""
    payload = json.loads(body)
    original = semantic["input"]
    text = prepared.text if prepared is not None else original
    try:
        proof = prepared.proof(original) if prepared is not None else None
    except ValueError as exc:
        raise ProjectError("Registered context representation changed.") from exc
    instructions = semantic["instructions"]
    if family in ("openai", "gateway"):
        actual = payload.get("input")
        matches = (actual == text or actual == [{"role": "user", "content": text}]) and payload.get(
            "instructions"
        ) == instructions
    elif family == "vertex":
        contents = payload.get("contents")
        system = payload.get("systemInstruction")
        matches = (
            contents == [{"role": "user", "parts": [{"text": text}]}]
            and isinstance(system, dict)
            and system.get("parts") == [{"text": instructions}]
        )
    else:
        matches = False
    if not matches:
        raise ProjectError("Admitted research native input differs from semantic intent.")
    context = json.loads(original)
    role = semantic["text"]["format"]["name"].removeprefix("research_")
    if role not in {"investigator", "skeptic"}:
        raise ProjectError("Unknown admitted context role.")
    semantic_sha = hashlib.sha256(
        json.dumps(semantic, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()
    retrieval = []
    for row in context.get("context_retrieval_results", []):
        if not isinstance(row, dict):
            raise ProjectError("Invalid admitted retrieval observation.")
        projected = {}
        for key in _RETRIEVAL_FIELDS:
            if key not in row:
                continue
            value = row[key]
            if key == "passage_ids":
                if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                    raise ProjectError("Invalid admitted passage identity.")
                projected[key] = list(value)
            elif value is None or isinstance(value, str):
                projected[key] = value
            else:
                raise ProjectError("Invalid admitted retrieval identity.")
        retrieval.append(projected)
    facts = {
        "version": VERSION,
        "kind": "native_wire_semantic_projection",
        "attempt_id": attempt_id,
        "provider": family,
        "role": role,
        "semantic_sha256": semantic_sha,
        "wire_sha256": hashlib.sha256(body).hexdigest(),
        "access": session_supervisor.role_access_summary(context),
        "context_retrieval_outcomes": retrieval,
    }
    if proof is not None and prepared is not None and prepared.config.enabled:
        facts["context_optimization"] = proof
    if peer_lineage is not None:
        facts["adaptive_history"] = adaptive_history_projection(context, peer_lineage)
    guidance = context.get("supervisor_guidance")
    guidance_id = context.get("supervisor_guidance_id")
    if (
        isinstance(guidance_id, str)
        and 0 < len(guidance_id) <= 128
        and isinstance(guidance, str)
        and 0 < len(guidance) <= 700
        and " INDEPENDENT SUPERVISOR PROCESS NUDGE (nonbinding, for this turn only): "
        + guidance
        + " This is only a request for clarity or reflection;"
        in instructions
    ):
        facts["guidance_receipt"] = "accepted_response_not_acknowledgment"
        facts["guidance_id"] = guidance_id
        facts["guidance_sha256"] = hashlib.sha256(guidance.encode("utf-8")).hexdigest()
    elif not guidance:
        facts["guidance_receipt"] = "none_in_saved_request"
    else:
        facts["guidance_receipt"] = "unknown"
    return {**facts, "projection_sha256": _digest(facts)}


def _valid_projection(evidence: Mapping[str, Any]) -> bool:
    def valid_sha(value: Any) -> bool:
        return (
            isinstance(value, str)
            and len(value) == 64
            and all(char in "0123456789abcdef" for char in value)
        )

    if not all(
        valid_sha(evidence.get(key))
        for key in ("wire_sha256", "semantic_sha256", "projection_sha256")
    ):
        return False
    for row in evidence["context_retrieval_outcomes"]:
        if not isinstance(row, dict) or not row.keys() <= set(_RETRIEVAL_FIELDS):
            return False
        for key, value in row.items():
            if key == "passage_ids":
                if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                    return False
            elif value is not None and not isinstance(value, str):
                return False
    if "context_optimization" in evidence and not valid_proof(evidence["context_optimization"]):
        return False
    if "adaptive_history" in evidence:
        history = evidence["adaptive_history"]
        if not valid_adaptive_history(history):
            return False
        # The detailed history and the preexisting compact observation must
        # agree; never accept two conflicting versions of delivery facts.
        if [
            {key: row[key] for key in _RETRIEVAL_FIELDS if key in row}
            for row in history["retrieval"]
        ] != evidence["context_retrieval_outcomes"]:
            return False
    status = evidence.get("guidance_receipt")
    if status == "accepted_response_not_acknowledgment":
        identifier = evidence.get("guidance_id")
        return (
            isinstance(identifier, str)
            and 0 < len(identifier) <= 128
            and valid_sha(evidence.get("guidance_sha256"))
        )
    return status in (None, "unknown", "none_in_saved_request") and not (
        "guidance_id" in evidence or "guidance_sha256" in evidence
    )


def accepted_evidence(step: Mapping[str, Any]) -> dict[str, Any] | None:
    """Only matched accepted terminal observations can establish delivery facts.

    This is not a financial-settlement assertion. Unknown monetary liability
    is retained separately by the provider admission ledger.
    """
    evidence = step.get(FIELD)
    receipt = step.get("inference_observation")
    provenance = step.get("provenance")
    semantic = step.get("semantic_checkpoint")
    if (
        not isinstance(evidence, dict)
        or not isinstance(receipt, dict)
        or not isinstance(provenance, dict)
        or not isinstance(semantic, dict)
    ):
        return None
    if (
        step.get("status") != "completed"
        or step.get("inference_admission_version") != VERSION
        or evidence.get("version") != VERSION
        or evidence.get("kind") != "native_wire_semantic_projection"
        or receipt.get("receipt_state") != "terminal"
        or not isinstance(receipt.get("claim_id"), str)
        or not receipt["claim_id"]
        or not isinstance(step.get("id"), str)
        or not isinstance(evidence.get("wire_sha256"), str)
        or len(evidence["wire_sha256"]) != 64
        or not isinstance(evidence.get("access"), dict)
        or not isinstance(evidence.get("context_retrieval_outcomes"), list)
        or evidence.get("attempt_id") != step["id"]
        or receipt.get("attempt_id") != step["id"]
        or provenance.get("attempt_id") != step["id"]
        or evidence.get("provider") not in ("openai", "vertex", "gateway")
        or evidence.get("provider") != receipt.get("provider")
        or evidence.get("provider") != provenance.get("provider")
        or (
            evidence.get("provider") == "gateway"
            and (
                not isinstance(receipt.get("observed_served_model"), str)
                or not isinstance(receipt.get("observed_served_effort"), str)
                or provenance.get("requested_model") != receipt.get("model")
                or provenance.get("model") != receipt.get("observed_served_model")
                or provenance.get("reasoning_effort") != receipt.get("observed_served_effort")
            )
        )
        or (
            evidence.get("provider") != "gateway"
            and provenance.get("model") != receipt.get("model")
        )
        or evidence.get("role") not in ("investigator", "skeptic")
        or evidence.get("role") != step.get("role")
        or semantic.get("role") != step.get("role")
        or semantic.get("version") != VERSION
        or not isinstance(evidence.get("semantic_sha256"), str)
        or len(evidence["semantic_sha256"]) != 64
        or evidence.get("semantic_sha256") != semantic.get("sha256")
        or receipt.get("request_sha256") != evidence["wire_sha256"]
        or not _valid_projection(evidence)
        or evidence.get("projection_sha256")
        != _digest({key: value for key, value in evidence.items() if key != "projection_sha256"})
    ):
        return None
    return evidence


def settled_evidence(
    step: Mapping[str, Any],
    *,
    path: str,
    project_id: str,
    session_id: str,
    budget: tuple[int, int, Literal["all_provider", "metered"], Decimal | None],
) -> dict[str, Any] | None:
    """Require independent ledger settlement before adaptive history can use a role."""
    from sigma.provider_settlement_proof import read_research_settlement

    evidence = accepted_evidence(step)
    if evidence is None:
        return None
    receipt = step["inference_observation"]
    provenance = step["provenance"]
    provenance_effort = provenance.get("reasoning_effort")
    if (
        not isinstance(provenance_effort, str)
        or not provenance_effort
        or not isinstance(receipt.get("claim_id"), str)
        or not isinstance(receipt.get("model"), str)
        or step.get("token_usage_status") != "reported"
    ):
        return None
    if evidence["provider"] == "gateway":
        if (
            provenance_effort != receipt.get("observed_served_effort")
            or not isinstance(receipt.get("observed_served_model"), str)
            or provenance.get("model") != receipt.get("observed_served_model")
        ):
            return None
        # Settlement is keyed to the original requested binding. Served model
        # and effort remain separate authenticated receipt evidence.
        settlement_effort = receipt.get("reasoning_effort")
    else:
        settlement_effort = provenance_effort
    if not isinstance(settlement_effort, str) or settlement_effort != step.get("reasoning_effort"):
        return None
    proof = read_research_settlement(
        path=path,
        project_id=project_id,
        session_id=session_id,
        attempt_id=step["id"],
        claim_id=receipt["claim_id"],
        wire_sha256=evidence["wire_sha256"],
        family=evidence["provider"],
        model=receipt["model"],
        effort=settlement_effort,
        budget=budget,
    )
    if proof is None:
        return None
    if evidence["provider"] == "gateway" and (
        proof.observed_served_model != receipt.get("observed_served_model")
        or proof.observed_served_effort != receipt.get("observed_served_effort")
    ):
        return None
    saved_usage = receipt.get("usage")
    expected_usage = asdict(proof.usage)
    # Saved pre-gateway evidence has no cache-write key. Omission is compatible
    # only when the original receipt has no such observation, never with zero.
    if (
        isinstance(saved_usage, dict)
        and "cache_write_input_tokens" not in saved_usage
        and proof.usage.cache_write_input_tokens is None
    ):
        expected_usage.pop("cache_write_input_tokens")
    if saved_usage != expected_usage:
        return None
    if step.get("token_usage") != {
        "input_tokens": proof.usage.input_tokens,
        "output_tokens": proof.usage.output_tokens,
        "cached_input_tokens": proof.usage.cached_input_tokens,
        "reasoning_tokens": proof.usage.reasoning_output_tokens,
    }:
        return None
    return evidence


# This projection is deliberately narrower than the native request. It cannot
# authorize passage restoration, recreate a provider message or stand in for
# financial settlement. Consumers must use the trusted settled reader.
_HISTORY_FIELDS = frozenset(_RETRIEVAL_FIELDS) | {
    "requested_by",
    "origin_cycle",
    "destination_role",
    "destination_cycle",
    "target",
    "artifact_id",
    "source_session_id",
    "source_strategy_id",
}
_HISTORY_CYCLES = {"origin_cycle", "destination_cycle"}


def _valid_history_string(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 256


def _valid_history_sha(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def valid_adaptive_history(value: Any) -> bool:
    if (
        not isinstance(value, dict)
        or set(value) != {"retrieval", "peer_lineage", "delivered_peer_ids"}
        or not isinstance(value["retrieval"], list)
        or not isinstance(value["peer_lineage"], dict)
        or not isinstance(value["delivered_peer_ids"], list)
        or len(value["retrieval"]) > 128
        or len(value["peer_lineage"]) > 128
    ):
        return False
    for row in value["retrieval"]:
        if not isinstance(row, dict) or not row.keys() <= _HISTORY_FIELDS:
            return False
        for key, item in row.items():
            if key in _HISTORY_CYCLES:
                if type(item) is not int or item < 1:
                    return False
            elif key == "passage_ids":
                if not isinstance(item, list) or not all(map(_valid_history_string, item)):
                    return False
            elif item is not None and not _valid_history_string(item):
                return False
    for identifier, lineage in value["peer_lineage"].items():
        if (
            not _valid_history_string(identifier)
            or not isinstance(lineage, dict)
            or set(lineage) != {"session_id", "strategy_id", "project_id", "digest"}
            or not all(
                _valid_history_string(lineage[key])
                for key in ("session_id", "strategy_id", "project_id")
            )
            or (lineage["digest"] is not None and not _valid_history_sha(lineage["digest"]))
        ):
            return False
    delivered = value["delivered_peer_ids"]
    return (
        all(_valid_history_string(identifier) for identifier in delivered)
        and len(delivered) == len(set(delivered))
        and set(delivered) <= value["peer_lineage"].keys()
    )


def adaptive_history_projection(
    context: Mapping[str, Any], lineage: Mapping[str, Any]
) -> dict[str, Any]:
    """Intersect server-authorized original identities with exact wire visibility."""
    rows = context.get("other_strategy_evidence", [])
    delivered = {
        row["artifact_id"]
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("artifact_id"), str)
        and row.get("artifact_id") in lineage
        and row.get("strategy_id") == lineage[row["artifact_id"]]["strategy_id"]
        and row.get("source_session_id") == lineage[row["artifact_id"]]["session_id"]
        and row.get("evidence_availability") != "pointer_only_original_not_supplied"
        and sum(
            item.get("artifact_id") == row["artifact_id"] for item in rows if isinstance(item, dict)
        )
        == 1
    }
    visible = delivered | {
        row["artifact_id"]
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("artifact_id"), str)
    }
    omitted = context.get("context_manifest", {}).get("omitted_peer_evidence", {})
    visible.update(omitted.get("artifact_ids", []))
    result = {
        "retrieval": [
            {key: item for key, item in row.items() if key in _HISTORY_FIELDS}
            for row in context.get("context_retrieval_results", [])
        ],
        "peer_lineage": {key: row for key, row in lineage.items() if key in visible},
        "delivered_peer_ids": sorted(delivered),
    }
    if not valid_adaptive_history(result):
        raise ProjectError("Invalid registered adaptive history projection.")
    return result


def recorded_optimization(
    step: Mapping[str, Any], config: OptimizationConfig
) -> dict[str, Any] | None:
    """Expose internally consistent recorded sizes, never raw-wire verification."""
    if step.get("observability_conflict") or "provider_input_audit" in step:
        return None
    evidence = accepted_evidence(step)
    if evidence is None:
        return None
    proof = evidence.get("context_optimization")
    if not isinstance(proof, dict) or not valid_proof(proof, config):
        return None
    request_bytes = step["inference_observation"].get("request_bytes")
    if type(request_bytes) is not int or request_bytes < proof["final_context_bytes"]:
        return None
    return {
        "basis": "recorded_native_projection_not_raw_wire_replay",
        "status": proof["status"],
        "baseline_context_bytes": proof["baseline_context_bytes"],
        "final_context_bytes": proof["final_context_bytes"],
        "saved_context_bytes": proof["baseline_context_bytes"] - proof["final_context_bytes"],
    }
