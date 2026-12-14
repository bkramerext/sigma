"""Private historical-project restoration for bounded live preflight.

Reuse the product's independent copy and atomic import. Reject transformations
outside explicit identity rebinding; never strip historical material to make
a preview eligible. This module grants no registration or execution authority.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sigma import project_bundle, project_copy, project_transfer
from sigma.projects import _decode as validate_project
from sigma.projects import local_projects_root
from sigma.research_history_lineage import rekeyed_origin
from sigma.rq_benchmarks import freeze

VERSION = "rq-historical-restore-v1"
_SESSION = re.compile(r"research-sessions/([0-9a-f-]{36})\.json$")
_CONFIGURATION = {"research-sessions/limits.json", "research-sessions/sequence.json"}
_OBLIGATIONS = "research-sessions/obligation-ids.json"


class HistoricalRestoreError(ValueError):
    """Finite rejection category; never embeds source content or paths."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@contextmanager
def restore_gate(reason: str) -> Iterator[None]:
    try:
        yield
    except HistoricalRestoreError:
        raise
    # The private transfer/restore boundary must not expose backend details.
    except Exception:  # noqa: BLE001
        raise HistoricalRestoreError(reason) from None


def decode_historical_export(raw: bytes) -> dict[str, bytes]:
    """Use the actual bounded v4 transfer decoder; keep legacy decoding intact."""
    with restore_gate("EXPORT_DECODER_REJECTED"):
        payload = _json(raw)
        if isinstance(payload, dict) and payload.get("version") == project_transfer.VERSION:
            # Passive diagnostics are not part of the supported historical
            # scientific restore, even if a diagnostic section is empty.
            if "diagnostics" in payload:
                raise HistoricalRestoreError("PRIVATE_DIAGNOSTICS_UNSUPPORTED")
            members = project_transfer.decode_bundle(payload)
        else:
            members = project_bundle._decode(payload)
    with restore_gate("PRIVATE_DIAGNOSTICS_UNSUPPORTED"):
        if any(project_bundle.private_diagnostic_member(name) for name in members):
            raise ValueError("Private diagnostics unsupported")
    return members


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _json(raw: bytes) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate historical JSON field")
            result[key] = value
        return result

    def invalid_constant(value: str) -> None:
        raise ValueError("Invalid historical JSON constant")

    return json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)


def _canonical(value: Any) -> str:
    return freeze({"value": value})


def _member_digest(name: str, data: bytes) -> str:
    return _canonical(_json(data)) if name.endswith(".json") else _sha(data)


def _inventory(members: dict[str, bytes]) -> dict[str, str]:
    return {name: _member_digest(name, data) for name, data in sorted(members.items())}


def _private_path(destination: str | Path) -> Path:
    root = local_projects_root()
    path = Path(destination)
    if (
        root.stat().st_mode & 0o077
        or not path.is_absolute()
        or path.parent != root
        or path.suffix != ".json"
        or path.is_symlink()
    ):
        raise ValueError("Use a distinct JSON project in an isolated owner-only local root")
    return path


def _sessions(members: dict[str, bytes]) -> dict[str, dict[str, Any]]:
    project_id = _json(members["project.json"])["id"]
    rows: dict[str, dict[str, Any]] = {}
    keys: set[str] = set()
    for name, raw in members.items():
        if not name.startswith("research-sessions/") or not name.endswith(".json"):
            continue
        if name in _CONFIGURATION or name == _OBLIGATIONS:
            continue
        match = _SESSION.fullmatch(name)
        if match is None:
            raise ValueError("Unrecognized historical session record")
        identifier = match.group(1)
        row = _json(raw)
        if (
            not isinstance(row, dict)
            or str(UUID(identifier)) != identifier
            or row.get("id") != identifier
            or row.get("project_id") != project_id
            or row.get("status") not in {"ended", "completed", "failed", "stopped", "paused"}
            or "matched_arm_admission" in row
            or "matched_arm_initial_questions" in row
            or not isinstance(row.get("idempotency_key"), str)
            or not row["idempotency_key"]
            or row["idempotency_key"] in keys
            or type(row.get("session_number")) is not int
            or row["session_number"] < 1
            or not isinstance(row.get("project_path"), str)
            or not Path(row["project_path"]).is_absolute()
            or not isinstance(row.get("artifacts"), list)
            or not isinstance(row.get("steps"), list)
            or any(
                not isinstance(step, dict) or step.get("status") == "running"
                for step in row["steps"]
            )
            or row.get("project_path") != str(Path(row["project_path"]))
            or not isinstance(row.get("strategy_runs", []), list)
            or any(
                not isinstance(branch, dict)
                or branch.get("status") in {"queued", "running"}
                or any(
                    branch.get(field) is not None
                    for field in (
                        "pending_investigation",
                        "pending_skeptic",
                        "pending_iteration_proposal",
                    )
                )
                for branch in row.get("strategy_runs", [])
            )
            or any(
                row.get(field) is not None for field in ("pending_investigation", "pending_skeptic")
            )
        ):
            raise ValueError("Historical session is active, incomplete, foreign or ambiguous")
        ledger = row.get("hard_budget_ledger")
        if ledger is not None and (
            not isinstance(ledger, dict)
            or ledger.get("strict_output_cap") is True
            or not isinstance(ledger.get("calls"), list)
            or any(
                not isinstance(call, dict)
                or call.get("status") not in {"settled", "rejected", "cancelled"}
                for call in ledger["calls"]
            )
        ):
            raise ValueError("Historical budget has an unresolved or bounded-arm liability")
        keys.add(row["idempotency_key"])
        rows[identifier] = row
    if not rows or len({row["session_number"] for row in rows.values()}) != len(rows):
        raise ValueError("Missing or ambiguous historical session roster")
    return rows


def _rebind(value: Any, mapping: dict[str, str]) -> Any:
    """Map exact scalar identity values only; never substitute substrings in prose."""
    if isinstance(value, str):
        return mapping.get(value, value)
    if isinstance(value, list):
        return [_rebind(item, mapping) for item in value]
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError("Historical identity mapping requires string keys")
            mapped = mapping.get(key, key)
            if mapped in result:
                raise ValueError("Historical identity mapping collision")
            result[mapped] = _rebind(item, mapping)
        return result
    return value


def _generated_obligation_aliases(
    original: bytes,
    copied: bytes,
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
) -> dict[str, dict[str, str]]:
    """Identify only aliases introduced by the already verified copy operation."""
    from sigma.project_obligation_ids import _record_fingerprints, _state

    before, after = _state(original), _state(copied)
    old_lookup = {**before["by_digest"], **before.get("digest_aliases", {})}
    new_lookup = {**after["by_digest"], **after.get("digest_aliases", {})}
    added = new_lookup.keys() - old_lookup.keys()
    result: dict[str, dict[str, str]] = {}
    for source, restored in pairs:
        old = _record_fingerprints(source)
        new = _record_fingerprints(restored)
        for (old_digest, old_group), (new_digest, new_group) in zip(old, new, strict=True):
            if new_digest not in added:
                continue
            if (
                old_digest not in old_lookup
                or old_lookup[old_digest] != new_lookup[new_digest]
                or old_group != new_group
            ):
                raise ValueError("Unsupported historical obligation alias correspondence")
            entry = {
                "original_digest": old_digest,
                "equivalence_key": new_group,
                "obligation_id": after.get("groups", {}).get(new_group, new_lookup[new_digest]),
            }
            if new_digest in result and result[new_digest] != entry:
                raise ValueError("Ambiguous generated historical obligation alias")
            result[new_digest] = entry
    if result.keys() != added:
        raise ValueError("Unaccounted generated historical obligation alias")
    return result


def original_obligation_aliases(row: dict[str, Any], receipt: dict[str, Any]) -> list[str]:
    """Project original aliases after full receipt verification at admission.

    Only a copy-created alias with the same canonical obligation and an
    actually retained original alias may be excluded. All other evidence
    remains in the projected row for the independent exact comparison.
    """
    generated = receipt["generated_obligation_aliases"]
    aliases = row.get("alias_ids", [])
    if not isinstance(aliases, list) or any(not isinstance(alias, str) for alias in aliases):
        raise ValueError("Invalid historical obligation aliases")
    retained = []
    for alias in aliases:
        entry = generated.get(alias)
        if entry is None:
            retained.append(alias)
        elif (
            entry["obligation_id"] != row.get("obligation_id")
            or entry["equivalence_key"] != row.get("equivalence_key")
            or entry["original_digest"] not in aliases
            or entry["original_digest"] in generated
        ):
            raise ValueError("Generated alias does not match original obligation")
    return retained


def restore_historical_project(
    bundle_bytes: bytes, expected_bundle_sha256: str, destination: str | Path
) -> dict[str, Any]:
    """Restore a pinned complete export, using existing private local import.

    The independently retained export must represent the exact historical
    boundary, not a later project with selected findings removed.
    Unsupported transformations fail *before* publishing the new project.
    """
    with restore_gate("RESTORE_DESTINATION_OR_DIGEST_REJECTED"):
        path = _private_path(destination)
        if os.path.lexists(path) or _sha(bundle_bytes) != expected_bundle_sha256:
            raise ValueError("Historical export digest differs or destination already exists")
    members = decode_historical_export(bundle_bytes)
    with restore_gate("HISTORICAL_PROJECT_OR_SESSION_REJECTED"):
        project_bundle.reject_matched_arm_publication(members)
        original = _json(members["project.json"])
        validate_project(original)
        old_rows = _sessions(members)
        paths = {row["project_path"] for row in old_rows.values()}
        if len(paths) != 1 or str(path) in paths:
            raise ValueError("Historical project path inventory is ambiguous")
        old_path = next(iter(paths))
    with restore_gate("HISTORICAL_REBIND_REJECTED"):
        new_project_id = str(uuid4())
        session_ids: dict[str, str] = {}
        prepared_members = dict(members)
        prepared_members["project.json"] = json.dumps(
            {**original, "id": new_project_id}, ensure_ascii=False
        ).encode()
        prepared = project_copy.rebase_copy(
            project_bundle.stored_bundle(prepared_members),
            source_id=original["id"],
            new_id=new_project_id,
            source_path=old_path,
            destination_path=str(path),
            session_ids_out=session_ids,
        )
        copied = project_bundle._decode(prepared)
        copied_rows = _sessions(copied)
        if set(session_ids) != set(old_rows) or set(session_ids.values()) != set(copied_rows):
            raise ValueError("Historical copy did not preserve the complete session roster")
        mapping = {
            original["id"]: new_project_id,
            old_path: str(path),
            **session_ids,
            **{
                row["idempotency_key"]: copied_rows[session_ids[identifier]]["idempotency_key"]
                for identifier, row in old_rows.items()
            },
            **{
                f"research-sessions/{old}.json": f"research-sessions/{new}.json"
                for old, new in session_ids.items()
            },
        }
        if len(mapping) != 2 + 3 * len(old_rows) or len(set(mapping.values())) != len(mapping):
            raise ValueError("Ambiguous historical identity correspondence")
        # v4 uses the canonical disk-backed paper namespace; the historical
        # .json runtime uses the product's existing transitional storage names.
        # Retain original inventory names in the receipt. No content rewrite is
        # allowed merely because an artifact has a storage alias.
        v4 = _json(bundle_bytes)["version"] == project_transfer.VERSION
        target_names = {
            name: mapping.get(name, project_copy._member_name(name) if v4 else name)
            for name in members
        }
        expected_names = set(target_names.values())
        if len(expected_names) != len(members) or expected_names != set(copied):
            raise ValueError("Historical copy changed member inventory")
        # Obligation namespace changes must be exactly the product's own audited
        # rebase operation. Compare every full saved record, not just its summary.
        expected_rows = {}
        for identifier, row in old_rows.items():
            expected = _rebind(row, mapping)
            # The copy introduces exactly one new lineage record, derived from
            # the independently pinned original, not from the copied bytes.
            # Bind it in the full member and receipt digests, rather than
            # excluding provenance from the custody comparison.
            origin = rekeyed_origin(row)
            expected["continuation_history_origin"] = origin
            if "source_session_id" in row:
                expected["source_session_id"] = origin["session_id"]
            expected_rows[identifier] = expected
        generated_aliases: dict[str, dict[str, str]] = {}
        if _OBLIGATIONS in members:
            from sigma.project_obligation_ids import rebase_obligation_ids

            pairs = [(row, expected_rows[identifier]) for identifier, row in old_rows.items()]
            expected_obligations = rebase_obligation_ids(members[_OBLIGATIONS], pairs)
            if _member_digest(_OBLIGATIONS, expected_obligations) != _member_digest(
                _OBLIGATIONS, copied[_OBLIGATIONS]
            ):
                raise ValueError("Historical obligation namespace changed unexpectedly")
            generated_aliases = _generated_obligation_aliases(
                members[_OBLIGATIONS], copied[_OBLIGATIONS], pairs
            )
        for name, data in members.items():
            target = target_names[name]
            if name == _OBLIGATIONS:
                continue
            match = _SESSION.fullmatch(name)
            if match is not None:
                expected = expected_rows[match.group(1)]
            elif name.endswith(".json"):
                expected = _rebind(_json(data), mapping)
            else:
                if copied[target] != data:
                    raise ValueError("Historical binary or text source bytes changed")
                continue
            if _canonical(expected) != _canonical(_json(copied[target])):
                raise ValueError("Historical copy changed content outside exact identity mapping")
        body = {
            "version": VERSION,
            "bundle_sha256": expected_bundle_sha256,
            "source_project_id": original["id"],
            "project_id": new_project_id,
            "project_path": str(path),
            "identity_mapping": mapping,
            "generated_obligation_aliases": generated_aliases,
            "original_members": _inventory(members),
            "restored_members": _inventory(copied),
            "history_record_sha256": {
                identifier: _canonical(row) for identifier, row in copied_rows.items()
            },
            "dispatch_authorized": False,
        }
    with restore_gate("HISTORICAL_IMPORT_REJECTED"):
        project_bundle.import_bundle(prepared, path, rekey_sessions=False)
    # Do not overwrite or delete a partially published candidate if verification
    # fails: retain it for operator investigation, never return a usable receipt.
    receipt = {**body, "sha256": freeze(body)}
    with restore_gate("HISTORICAL_RECEIPT_REJECTED"):
        verify_historical_restore(path, receipt, receipt["sha256"], list(copied_rows.values()))
    return receipt


def verify_historical_restore(
    path: str | Path,
    receipt: dict[str, Any],
    expected_receipt_sha256: str,
    records: list[dict[str, Any]],
) -> None:
    """Verify original restored history before preview and locked admission.

    Only session limits and sequence bookkeeping may change; the caller must
    independently enforce the actual frozen limits. No scientific member may
    be missing, added or altered. Caller must supply the actual full record
    snapshot and separately reject unavailable records.
    """
    path = _private_path(path)
    if (
        not isinstance(receipt, dict)
        or receipt.get("version") != VERSION
        or receipt.get("project_path") != str(path)
        or receipt.get("sha256") != expected_receipt_sha256
        or freeze({key: value for key, value in receipt.items() if key != "sha256"})
        != expected_receipt_sha256
        or receipt.get("dispatch_authorized") is not False
        or path.stat().st_uid != os.geteuid()
        or path.stat().st_mode & 0o077
    ):
        raise ValueError("Invalid private historical restore receipt")
    members = project_bundle._decode(project_bundle.read_bundle(path))
    actual = _inventory(members)
    expected = receipt["restored_members"]
    if {key: value for key, value in actual.items() if key not in _CONFIGURATION} != {
        key: value for key, value in expected.items() if key not in _CONFIGURATION
    } or _json(members["project.json"])["id"] != receipt["project_id"]:
        raise ValueError("Historical project or source members changed after restoration")
    stored_rows = _sessions(members)
    actual_rows = {row["id"]: _canonical(row) for row in records}
    if (
        len(actual_rows) != len(records)
        or actual_rows != receipt["history_record_sha256"]
        or {key: _canonical(row) for key, row in stored_rows.items()} != actual_rows
    ):
        raise ValueError("Actual historical record snapshot differs from restoration")
