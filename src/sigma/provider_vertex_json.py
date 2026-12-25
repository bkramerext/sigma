"""Vertex adaptation for domain-validated JSON (not provider schema enforcement).

Research supplies its unchanged domain schema. Large closed/nested schemas can
exceed Vertex's native structured-output grammar limits, so the adapter sends
the full contract as an instruction and requests JSON MIME output. Domain
validation, exact-wire admission, accounting and acceptance remain mandatory.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class VertexDomainJSON:
    schema: Mapping[str, Any]

    def instructions(self, original: str | None) -> str:
        contract = json.dumps(
            self.schema, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        )
        prefix = original + "\n\n" if original else ""
        return (
            prefix + "Return exactly one JSON object, with no markdown fences or commentary. "
            "Follow this complete JSON Schema, including required fields and all constraints:\n"
            + contract
        )

    def normalize_config(self, config: dict[str, Any]) -> None:
        """Upgrade an SDK text request to JSON MIME without a native grammar.

        Never hand the domain schema to the SDK: its native schema translator
        can reject or duplicate the contract before the transport sees it.
        """
        if config.get("responseMimeType") not in (None, "text/plain") or (
            {"responseJsonSchema", "responseSchema"} & config.keys()
        ):
            raise ValueError("Expected a Vertex text request without a native grammar.")
        config["responseMimeType"] = "application/json"

    def matches_wire(self, payload: Mapping[str, Any], text: str, instructions: str) -> bool:
        """Verify the actual admitted request against the provider-neutral contract."""
        config = payload.get("generationConfig")
        system = payload.get("systemInstruction")
        return (
            isinstance(config, dict)
            and config.get("responseMimeType") == "application/json"
            and "responseJsonSchema" not in config
            and "responseSchema" not in config
            and payload.get("contents") == [{"role": "user", "parts": [{"text": text}]}]
            and isinstance(system, dict)
            and system.get("parts") == [{"text": self.instructions(instructions)}]
        )


def rejection_category(body: bytes | bytearray, status: int | None) -> str | None:
    """Classify a bounded Google error envelope without exposing remote text."""
    if status != 400:
        return None
    try:
        value = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        return "invalid_request"
    error = value.get("error") if isinstance(value, dict) else None
    if not isinstance(error, dict):
        return "invalid_request"
    # Never return a provider-supplied string. Terms are diagnostic hints,
    # not proof of usage settlement or a reason to dispatch another call.
    message = error.get("message")
    detail = error.get("details")
    hint = " ".join(
        item
        for item in (message, json.dumps(detail, ensure_ascii=False) if detail is not None else "")
        if isinstance(item, str)
    ).lower()
    if any(
        term in hint
        for term in (
            "response_schema",
            "response schema",
            "responseschema",
            "response_json_schema",
            "responsejsonschema",
            "schema complexity",
            "schema is too complex",
        )
    ):
        return "response_schema"
    if any(
        term in hint
        for term in (
            "thinking_config",
            "thinkingconfig",
            "thinking level",
            "thinking budget",
            "thinkinglevel",
        )
    ):
        return "thinking_configuration"
    if any(
        term in hint
        for term in (
            "max_output_tokens",
            "maxoutputtokens",
            "max output tokens",
            "token limit",
            "too many tokens",
        )
    ):
        return "token_limit"
    return "invalid_argument" if error.get("status") == "INVALID_ARGUMENT" else "invalid_request"
