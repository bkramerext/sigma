"""Immutable supplied-source generations; active authority is never historical authority.

The session owner supplies locking, acquisition, readiness and dispatch fences.
This module is deliberately pure: no fetching, model calls or storage writes.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from sigma.projects import ProjectError

FIELD = "source_material_versions"
WIRE_FIELD = "source_material_generation"
_HEX = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"uploaded-(?:pdf|link):[0-9a-f]{32}")
# Mirror the native versioned acquisition bounds without a dependency cycle.
_MAX_RAW_BYTES = 12 * 1024 * 1024
_MEDIA_TYPES = {
    "application/pdf",
    "text/plain",
    "text/html",
    "application/octet-stream",
    "binary/octet-stream",
    "application/x-pdf",
}


def _hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _digest(value: Any) -> bool:
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def descriptor(row: Mapping[str, Any]) -> dict[str, Any]:
    identifier = row.get("id")
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
        raise ProjectError("Invalid supplied source identity.")
    if identifier.startswith("uploaded-pdf:"):
        value = row.get("sha256")
        if not _digest(value):
            raise ProjectError("Invalid supplied PDF digest.")
        return {"id": identifier, "sha256": value}
    url = row.get("url")
    imported = row.get("import_sha256")
    if (
        not isinstance(url, str)
        or not url.startswith(("https://", "http://"))
        or not url.strip()
        or (imported is not None and not _digest(imported))
    ):
        raise ProjectError("Invalid supplied link descriptor.")
    return {"id": identifier, "url": url, "import_sha256": imported}


def descriptor_key(row: Mapping[str, Any]) -> str:
    return _hash(descriptor(row))


def _descriptors(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = [descriptor(row) for row in rows]
    if len({row["id"] for row in result}) != len(result):
        raise ProjectError("Duplicate supplied source identity.")
    return result


def selection_digest(rows: list[dict[str, Any]]) -> str:
    return _hash(_descriptors(rows))


def _valid_source(row: Any, selected: dict[str, Any]) -> bool:
    if not isinstance(row, dict) or descriptor(row) != selected:
        return False
    quality = row.get("extraction_quality")
    if quality is not None and not isinstance(quality, dict):
        return False
    key = row.get("source_version_key")
    if key is not None and key != descriptor_key(selected):
        return False
    if row.get("status") == "unavailable":
        return (
            not row.get("excerpt")
            and row.get("excerpt_sha256") is None
            and isinstance(row.get("reason"), str)
            and bool(row["reason"].strip())
        )
    if key is not None and (
        row.get("retrieval_status") != "retrieved"
        or row.get("incomplete_extract") is not False
        or (quality or {}).get("state") != "adequate"
        or not _digest(row.get("content_sha256"))
        or (
            "url" in selected
            and (
                row.get("content_type") not in _MEDIA_TYPES
                or not isinstance(row.get("resolved_url"), str)
                or not row["resolved_url"]
            )
        )
    ):
        return False
    text = row.get("excerpt")
    content = row.get("content_sha256") or row.get("sha256")
    return bool(
        row.get("status") == "retrieved"
        and isinstance(text, str)
        and 0 < len(text) <= 512_000
        and text.strip()
        and hashlib.sha256(text.encode()).hexdigest() == row.get("excerpt_sha256")
        and _digest(content)
        and not row.get("incomplete_extract")
        and (quality or {}).get("state") not in ("partial", "inadequate")
        and (not selected.get("sha256") or selected["sha256"] == content)
        and (not selected.get("import_sha256") or selected["import_sha256"] == content)
    )


def _scope(record: Mapping[str, Any]) -> tuple[Any, Any]:
    return record.get("project_id"), record.get("id")


def _receipt_scope(
    record: Mapping[str, Any], receipt: Mapping[str, Any]
) -> bool:
    scope = (receipt.get("project_id"), receipt.get("session_id"))
    if scope == _scope(record):
        return all(isinstance(value, str) and value for value in scope)
    mapping = record.get("source_material_origin_scopes")
    return (
        isinstance(mapping, list)
        and any(
            isinstance(row, dict)
            and row.get("project_id") == scope[0]
            and row.get("session_id") == scope[1]
            and row.get("target_project_id") == record.get("project_id")
            and row.get("target_session_id") == record.get("id")
            and receipt.get("sha256") in row.get("receipt_sha256s", [])
            for row in mapping
        )
    )


def _generations(record: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    registry = record.get(FIELD)
    if (
        not isinstance(registry, dict)
        or type(registry.get("schema")) is not int
        or registry["schema"] != 1
    ):
        return None
    rows = registry.get("generations")
    if not isinstance(rows, list) or not rows:
        return None
    if type(registry.get("active")) is not int or registry["active"] != len(rows) - 1:
        return None
    try:
        legacy_rows: list[dict[str, Any]] = []
        for number, receipt in enumerate(rows):
            if not isinstance(receipt, dict):
                return None
            if (
                type(receipt.get("generation")) is not int
                or receipt["generation"] != number
                or receipt.get("parent") != (number - 1 if number else None)
                or (number > 0 and type(receipt.get("parent")) is not int)
                or not _receipt_scope(record, receipt)
                or not isinstance(receipt.get("boundary"), dict)
                or not isinstance(receipt.get("descriptors"), list)
                or not isinstance(receipt.get("sources"), list)
                or receipt.get("sha256")
                != _hash({key: value for key, value in receipt.items() if key != "sha256"})
            ):
                return None
            descriptors = receipt["descriptors"]
            if (
                _descriptors(descriptors) != descriptors
                or receipt.get("selection_sha256") != selection_digest(descriptors)
                or len(descriptors) != len(receipt["sources"])
                or not all(
                    _valid_source(source, selected)
                    for source, selected in zip(receipt["sources"], descriptors, strict=True)
                )
            ):
                return None
            keyless = [
                row for row in _materialize(record, receipt) if not row.get("source_version_key")
            ]
            if number == 0 and receipt["boundary"].get("kind") == "legacy_frozen_selection":
                legacy_rows = keyless
            elif any(row not in legacy_rows for row in keyless):
                # A newly invented keyless row is not an authenticated modern
                # acquisition. Only exact originals from migration can recur.
                return None
    except (TypeError, ValueError, AttributeError, KeyError, ProjectError):
        return None
    return rows


def current_receipt(record: Mapping[str, Any]) -> dict[str, Any] | None:
    rows = _generations(record)
    return rows[-1] if rows else None


def _materialize(
    record: Mapping[str, Any], receipt: Mapping[str, Any]
) -> list[dict[str, Any]]:
    sources = deepcopy(receipt["sources"])
    old_session = receipt["session_id"]
    new_session = record.get("id")
    if old_session != new_session and isinstance(new_session, str):
        old_prefix = f"artifacts/source_material/snapshots/{old_session}/"
        new_prefix = f"artifacts/source_material/snapshots/{new_session}/"
        for source in sources:
            path = source.get("snapshot_path")
            if isinstance(path, str) and path.startswith(old_prefix):
                source["snapshot_path"] = new_prefix + path[len(old_prefix) :]
    return sources


def current_rows(record: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    if FIELD not in record:
        return None
    receipt = current_receipt(record)
    if receipt is None:
        return []
    rows = _materialize(record, receipt)
    if record.get("uploaded_project_evidence") != rows:
        return []
    stage = record.get("supplied_evidence_compilation")
    if not isinstance(stage, dict) or stage.get("sources") != rows:
        return []
    return rows


def wire_reference(record: Mapping[str, Any]) -> dict[str, Any] | None:
    receipt = current_receipt(record)
    if receipt is None:
        return None
    expected = _materialize(record, receipt)
    stage = record.get("supplied_evidence_compilation")
    if (
        record.get("uploaded_project_evidence") != expected
        or not isinstance(stage, dict)
        or stage.get("sources") != expected
    ):
        return None
    return {"generation": receipt["generation"], "sha256": receipt["sha256"]}


def _legacy_rows(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    stage = record.get("supplied_evidence_compilation")
    rows = stage.get("sources") if isinstance(stage, dict) else None
    if not isinstance(rows, list):
        rows = record.get("uploaded_project_evidence") or []
    if not isinstance(rows, list):
        raise ProjectError("Invalid saved Source Material.")
    if not rows:
        return []
    if isinstance(stage, dict) and stage.get("status") not in (None, "completed"):
        raise ProjectError("Unsettled legacy Source Material cannot be activated.")
    return deepcopy(rows)


def initialize(record: dict[str, Any]) -> None:
    if FIELD in record:
        if current_receipt(record) is None or wire_reference(record) is None:
            raise ProjectError("Invalid saved Source Material generation.")
        return
    sources = _legacy_rows(record)
    activate(
        record,
        sources,
        sources,
        {"kind": "legacy_frozen_selection", "historical_generation_known": False},
    )


def activate(
    record: dict[str, Any],
    inputs: list[dict[str, Any]],
    sources: list[dict[str, Any]],
    boundary: dict[str, Any],
) -> dict[str, Any]:
    """Append a settled receipt, replacing only the active projection.

    Caller owns the lock and the durable commit. Acquisition and size checks
    must already have passed; this function does not authorize dispatch.
    """
    existing = _generations(record) if FIELD in record else []
    if existing is None or (existing and wire_reference(record) is None):
        raise ProjectError("Invalid saved Source Material generation.")
    generation = len(existing)
    selected = _descriptors(inputs)
    if len(selected) != len(sources) or not all(
        _valid_source(row, spec)
        for row, spec in zip(sources, selected, strict=True)
    ):
        raise ProjectError("Invalid compiled Source Material identity or extract.")
    if generation or boundary.get("kind") != "legacy_frozen_selection":
        legacy_rows = (
            _materialize(record, existing[0])
            if existing and existing[0]["boundary"].get("kind") == "legacy_frozen_selection"
            else []
        )
        if any(
            not row.get("source_version_key") and row not in legacy_rows for row in sources
        ):
            raise ProjectError("Unverified keyless Source Material version.")
    project_id, session_id = _scope(record)
    if not all(isinstance(value, str) and value for value in (project_id, session_id)):
        raise ProjectError("Source Material scope missing.")
    receipt = {
        "generation": generation,
        "parent": generation - 1 if generation else None,
        "project_id": project_id,
        "session_id": session_id,
        "selection_sha256": selection_digest(inputs),
        "descriptors": selected,
        "sources": deepcopy(sources),
        "boundary": deepcopy(boundary),
    }
    receipt["sha256"] = _hash(receipt)
    record[FIELD] = {"schema": 1, "active": generation, "generations": [*existing, receipt]}
    record["uploaded_project_evidence"] = deepcopy(sources)
    stage = record.setdefault("supplied_evidence_compilation", {})
    stage.update(
        status="completed",
        sources=deepcopy(sources),
        total=len(sources),
        completed_count=len(sources),
    )
    return deepcopy(receipt)


def historical_rows(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Inventory only; not permission to cite an old source in a new role."""
    generations = _generations(record)
    if generations is None:
        return []
    unique: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
    for receipt in generations:
        for row in _materialize(record, receipt):
            key = (row["id"], row.get("content_sha256") or row.get("sha256"), row.get("excerpt_sha256"))
            unique[key] = row
    return list(unique.values())


def as_of_rows(
    record: Mapping[str, Any], context: Mapping[str, Any]
) -> list[dict[str, Any]] | None:
    """Only for a server-validated historical wire, never a fresh role grant."""
    if FIELD not in record:
        return None
    generations = _generations(record)
    if generations is None:
        return []
    ref = context.get(WIRE_FIELD)
    if ref is None:
        first = generations[0]
        if first["boundary"].get("kind") != "legacy_frozen_selection":
            return []
        # Old bodies predate the receipt; their actual supplied passage rows
        # are checked separately against these original extracts.
        return deepcopy(first["sources"])
    if not isinstance(ref, dict) or set(ref) != {"generation", "sha256"}:
        return []
    number = ref.get("generation")
    if type(number) is not int or not 0 <= number < len(generations):
        return []
    receipt = generations[number]
    if receipt["sha256"] != ref["sha256"]:
        return []
    return deepcopy(receipt["sources"])


def reuse_rows(record: Mapping[str, Any], inputs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Candidates only. Caller must verify original backing bytes before reuse."""
    generations = _generations(record)
    if generations is None:
        return []
    by_descriptor: dict[str, dict[str, Any]] = {}
    for receipt in generations:
        for row in _materialize(record, receipt):
            if row.get("status") == "retrieved":
                by_descriptor[descriptor_key(row)] = row
    return [
        deepcopy(by_descriptor[key])
        for row in inputs
        if (key := descriptor_key(row)) in by_descriptor
    ]


def preserve_copy(
    original: Mapping[str, Any], copied: dict[str, Any]
) -> None:
    """Keep original receipts immutable; derive only current ownership paths.

    Called by the existing trusted project-copy transaction, not on arbitrary
    imported model output. Original scope receipts cannot grant foreign access.
    """
    if FIELD not in original:
        return
    generations = _generations(original)
    if generations is None or wire_reference(original) is None:
        raise ProjectError("Cannot copy invalid Source Material lineage.")
    copied[FIELD] = deepcopy(original[FIELD])
    groups: dict[tuple[str, str], list[str]] = {}
    for receipt in generations:
        key = (receipt["project_id"], receipt["session_id"])
        groups.setdefault(key, []).append(receipt["sha256"])
    copied["source_material_origin_scopes"] = [
        {
            "project_id": project_id,
            "session_id": session_id,
            "target_project_id": copied["project_id"],
            "target_session_id": copied["id"],
            "receipt_sha256s": hashes,
        }
        for (project_id, session_id), hashes in groups.items()
    ]
    rows = _materialize(copied, generations[-1])
    copied["uploaded_project_evidence"] = rows
    copied["supplied_evidence_compilation"]["sources"] = deepcopy(rows)


def valid_historical_reference(
    record: Mapping[str, Any], context: Mapping[str, Any]
) -> bool:
    if FIELD not in record:
        return True
    generations = _generations(record)
    if not generations:
        return False
    ref = context.get(WIRE_FIELD)
    if ref is None:
        return generations[0]["boundary"].get("kind") == "legacy_frozen_selection"
    if not isinstance(ref, dict) or set(ref) != {"generation", "sha256"}:
        return False
    number = ref.get("generation")
    return bool(
        type(number) is int
        and 0 <= number < len(generations)
        and generations[number]["sha256"] == ref["sha256"]
    )


def validate_archive(members: Mapping[str, bytes], project_id: str) -> None:
    """Validate versioned session lineage and immutable raw receipts on import.

    Legacy extract-only records retain unknown raw provenance. Coherence
    checks are not authentication against a complete archive rewrite.
    """
    for name, raw in members.items():
        match = re.fullmatch(r"research-sessions/([0-9a-f-]{36})\.json", name)
        if match is None:
            continue
        record = json.loads(raw)
        if not isinstance(record, dict) or FIELD not in record:
            continue
        if record.get("id") != match[1] or record.get("project_id") != project_id:
            raise ProjectError("Foreign Source Material session in archive.")
        generations = _generations(record)
        if generations is None or wire_reference(record) is None:
            raise ProjectError("Invalid Source Material lineage in archive.")
        for receipt in generations:
            for source in _materialize(record, receipt):
                if source.get("status") != "retrieved":
                    continue
                key = source.get("source_version_key")
                if key is None:
                    continue  # Legacy exact extract; raw verification not asserted.
                spec = descriptor(source)
                if key != descriptor_key(spec):
                    raise ProjectError("Invalid Source Material version in archive.")
                source_id = spec["id"].split(":", 1)[1]
                stem = (
                    f"artifacts/source_material/snapshots/{record['id']}/"
                    f"{source_id}/versions/{key}/source"
                )
                binary_name = stem + (".pdf" if "sha256" in spec else ".bin")
                path = binary_name if "sha256" in spec else stem
                binary = members.get(binary_name)
                metadata = members.get(stem + ".json")
                if (
                    binary is None
                    or len(binary) > _MAX_RAW_BYTES
                    or metadata is None
                    or source.get("snapshot_path") != path
                ):
                    raise ProjectError("Missing Source Material version bytes in archive.")
                saved = json.loads(metadata)
                if not isinstance(saved, dict):
                    raise ProjectError("Invalid Source Material raw receipt in archive.")
                digest = hashlib.sha256(binary).hexdigest()
                if (
                    saved.get("descriptor") != spec
                    or saved.get("version_key") != key
                    or saved.get("content_sha256") != digest
                    or source.get("content_sha256") != digest
                    or saved.get("compiled")
                    != {field: value for field, value in source.items() if field != "snapshot_path"}
                    or ("sha256" in spec and not binary.startswith(b"%PDF-"))
                ):
                    raise ProjectError("Source Material version hash or receipt mismatch in archive.")
