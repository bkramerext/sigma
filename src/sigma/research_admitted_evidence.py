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
        "wire_sha256": hashlib.sha256(body).hexdigest(),
        "access": session_supervisor.role_access_summary(context),
        "context_retrieval_outcomes": retrieval,
    }
    return {**facts, "projection_sha256": _digest(facts)}


def accepted_evidence(step: Mapping[str, Any]) -> dict[str, Any] | None:
    """Only matched accepted terminal observations can establish delivery facts.

    This is not a financial-settlement assertion. Unknown monetary liability
    is retained separately by the provider admission ledger.
    """
    evidence = step.get(FIELD)
    receipt = step.get("inference_observation")
    provenance = step.get("provenance")
    if not all(isinstance(item, dict) for item in (evidence, receipt, provenance)):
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
        or evidence.get("provider") != receipt.get("provider")
        or evidence.get("provider") != provenance.get("provider")
        or receipt.get("request_sha256") != evidence["wire_sha256"]
        or evidence.get("projection_sha256")
        != _digest({key: value for key, value in evidence.items() if key != "projection_sha256"})
    ):
        return None
    return evidence
