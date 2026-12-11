"""Accepted native-wire evidence for admitted roles; never legacy audit emulation."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from sigma import session_supervisor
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
    body: bytes, family: str, semantic: Mapping[str, Any], attempt_id: str
) -> dict[str, Any]:
    """Project only the exact delivered input, after the credential exclusion check."""
    payload = json.loads(body)
    text = semantic["input"]
    instructions = semantic["instructions"]
    if family == "openai":
        actual = payload.get("input")
        matches = (
            actual == text or actual == [{"role": "user", "content": text}]
        ) and payload.get("instructions") == instructions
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
    context = json.loads(text)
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
                if not isinstance(value, list) or any(
                    not isinstance(item, str) for item in value
                ):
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


def _valid_sha(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(char in "0123456789abcdef" for char in value)
    )


def _valid_projection(evidence: Mapping[str, Any]) -> bool:
    for row in evidence["context_retrieval_outcomes"]:
        if not isinstance(row, dict) or not set(row).issubset(_RETRIEVAL_FIELDS):
            return False
        for key, value in row.items():
            if key == "passage_ids":
                if not isinstance(value, list) or any(
                    not isinstance(item, str) for item in value
                ):
                    return False
            elif value is not None and not isinstance(value, str):
                return False
    guidance = evidence.get("guidance_receipt")
    if guidance == "accepted_response_not_acknowledgment":
        identifier = evidence.get("guidance_id")
        return (
            isinstance(identifier, str)
            and 0 < len(identifier) <= 128
            and _valid_sha(evidence.get("guidance_sha256"))
        )
    return guidance in (None, "unknown", "none_in_saved_request") and not (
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
        or not receipt.get("claim_id")
        or not isinstance(step.get("id"), str)
        or not isinstance(evidence.get("wire_sha256"), str)
        or len(evidence["wire_sha256"]) != 64
        or not isinstance(evidence.get("access"), dict)
        or not isinstance(evidence.get("context_retrieval_outcomes"), list)
        or evidence.get("attempt_id") != step["id"]
        or receipt.get("attempt_id") != step["id"]
        or provenance.get("attempt_id") != step["id"]
        or evidence.get("provider") not in {"openai", "vertex"}
        or evidence.get("provider") != receipt.get("provider")
        or evidence.get("provider") != provenance.get("provider")
        or provenance.get("model") != receipt.get("model")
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
