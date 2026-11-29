"""Project-wide, persistent compact identifiers for research obligations.

Each normalized obligation identity is mapped to a monotonically allocated
project-local alias (o1, o2, ...). The mapping is a project member, so JSON
exports and imports preserve it. Saved legacy 64-digit IDs are never rewritten.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sigma.obligation_lifecycle import artifact_notes, group_digest, legacy_digest, note_scope
from sigma.project_bundle import _decode, read_bundle, read_file, transform_members
from sigma.projects import ProjectError, _stage, project_path, project_write_lock

_MEMBER = "research-sessions/obligation-ids.json"


class AliasLookup(dict[str, str]):
    """Unambiguous aliases and separately qualified historical compact IDs."""

    def __init__(
        self,
        values: dict[str, str],
        ambiguous_ids: set[str],
        group_aliases: dict[str, list[str]] | None = None,
    ):
        super().__init__(values)
        self.ambiguous_ids = ambiguous_ids
        self.group_aliases = group_aliases or {}


def _event_id(canonical_id: str, alias_id: str) -> str:
    return hashlib.sha256(f"canonical-alias-v1:{canonical_id}:{alias_id}".encode()).hexdigest()


def _recorded_time(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return datetime.fromisoformat(value).tzinfo is not None
    except ValueError:
        return False


def _validate_events(state: dict[str, Any]) -> None:
    """Reject invalid event records; never infer an absent historical timestamp."""
    events = state.get("alias_events")
    if events is None:
        if "alias_history_recording_started_at" in state or "alias_history_complete" in state:
            raise ValueError("Incomplete obligation event state")
        return
    start = state.get("alias_history_recording_started_at")
    if (
        not isinstance(events, dict)
        or not isinstance(start, str)
        or not _recorded_time(start)
        or type(state.get("alias_history_complete")) is not bool
    ):
        raise ValueError("Invalid obligation event state")
    lookup = {**state["by_digest"], **state.get("digest_aliases", {})}
    groups = state.get("groups", {})
    started = datetime.fromisoformat(start)
    for key, row in events.items():
        if (
            not isinstance(row, dict)
            or row.get("kind") != "canonical_alias_recorded"
            or not isinstance(row.get("alias_id"), str)
            or row["alias_id"] not in lookup
            or not isinstance(row.get("canonical_id"), str)
            or lookup[row["alias_id"]] != row["canonical_id"]
            or not isinstance(row.get("equivalence_key"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", row["equivalence_key"])
            or groups.get(row["equivalence_key"]) != row["canonical_id"]
            or row.get("event_id") != key
            or key != _event_id(row["canonical_id"], row["alias_id"])
            or not _recorded_time(row.get("merge_at"))
            or row.get("observed_at") != row["merge_at"]
            or datetime.fromisoformat(row["merge_at"]) < started
        ):
            raise ValueError("Invalid canonical alias event")


def _state(raw: bytes | None) -> dict[str, Any]:
    try:
        state = json.loads(raw) if raw is not None else {"next": 1, "by_digest": {}}
        next_value = state["next"]
        mapping = state["by_digest"]
        groups = state.get("groups", {})
        aliases = state.get("digest_aliases", {})
        ambiguous = state.get("ambiguous_digests", [])
        owners = state.get("digest_groups", {})
        if (
            type(next_value) is not int
            or next_value < 1
            or not all(isinstance(value, dict) for value in (mapping, groups, aliases))
            or not isinstance(owners, dict)
            or any(
                not isinstance(key, str)
                or not re.fullmatch(r"[0-9a-f]{64}", key)
                or not isinstance(value, str)
                or value not in groups
                for key, value in owners.items()
            )
            or not isinstance(ambiguous, list)
            or any(
                not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key)
                for key in ambiguous
            )
            or len(set(ambiguous)) != len(ambiguous)
        ):
            raise ValueError("Invalid obligation alias map")
        for values in (mapping, groups, aliases):
            if any(
                not isinstance(key, str)
                or not re.fullmatch(r"[0-9a-f]{64}", key)
                or not isinstance(value, str)
                or not re.fullmatch(r"o[1-9][0-9]*", value)
                or int(value[1:]) >= next_value
                for key, value in values.items()
            ):
                raise ValueError("Invalid obligation fingerprint or ID")
        if (
            len(set(mapping.values())) != len(mapping)
            or len(set(groups.values())) != len(groups)
            or any(key in mapping for key in aliases)
            or not set(aliases.values()) <= set(mapping.values()) | set(groups.values())
        ):
            raise ValueError("Ambiguous obligation alias map")
        _validate_events(state)
        return state
    except (ValueError, TypeError, KeyError, UnicodeDecodeError) as exc:
        raise ProjectError("Project obligation ID allocation state is invalid") from exc


def _encode_state(state: dict[str, Any]) -> bytes:
    return (json.dumps(state, sort_keys=True) + "\n").encode()


def _allocate(state: dict[str, Any]) -> str:
    identifier = f"o{state['next']}"
    state["next"] += 1
    return identifier


def _fingerprint(value: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ProjectError("Invalid obligation identity fingerprint")


def _update(raw: bytes | None, identities: list[str]) -> tuple[bytes, dict[str, str]]:
    state = _state(raw)
    mapping = state["by_digest"]
    aliases = state.get("digest_aliases", {})
    for digest in dict.fromkeys(identities):
        _fingerprint(digest)
        if digest not in mapping and digest not in aliases:
            mapping[digest] = _allocate(state)
            if "alias_events" in state:
                state["alias_history_complete"] = False
    lookup = {**mapping, **aliases}
    return _encode_state(state), {digest: lookup[digest] for digest in identities}


def _claims(
    state: dict[str, Any], requested: dict[str, list[str]]
) -> tuple[dict[str, set[str]], set[str]]:
    """Combine current observations with durable prior ownership."""
    groups = state.get("groups", {})
    lookup = {**state["by_digest"], **state.get("digest_aliases", {})}
    owner_by_id: dict[str, str] = {identifier: key for key, identifier in groups.items()}
    owners = state.get("digest_groups", {})
    claims: dict[str, set[str]] = {}
    for key, digests in requested.items():
        for digest in digests:
            candidates = claims.setdefault(digest, set())
            candidates.add(key)
            identifier = lookup.get(digest)
            prior = owners.get(digest) or (
                owner_by_id.get(identifier) if isinstance(identifier, str) else None
            )
            if prior is not None:
                candidates.add(prior)
    ambiguous = set(state.get("ambiguous_digests", []))
    ambiguous.update(digest for digest, keys in claims.items() if len(keys) > 1)
    return claims, ambiguous


def _alias_result(
    state: dict[str, Any],
    requested: dict[str, list[str]],
    ambiguous: set[str],
    selected: dict[str, str],
) -> AliasLookup:
    lookup = {**state["by_digest"], **state.get("digest_aliases", {})}
    groups = {**state.get("groups", {}), **selected}
    owners = state.get("digest_groups", {})
    claims, _ = _claims(state, requested)
    owners_by_id = {identifier: key for key, identifier in groups.items()}
    ambiguous_ids = {lookup[digest] for digest in ambiguous if digest in lookup}
    id_claims: dict[str, set[str]] = {}
    digest_owners: dict[str, str] = {}
    for digest, identifier in lookup.items():
        if digest in ambiguous:
            continue
        keys = claims.get(digest, set())
        owner = owners.get(digest) or owners_by_id.get(identifier)
        if owner is not None:
            keys = keys | {owner}
        if len(keys) != 1:
            continue
        key = next(iter(keys))
        digest_owners[digest] = key
        id_claims.setdefault(identifier, set()).add(key)
    ambiguous_ids.update(identifier for identifier, keys in id_claims.items() if len(keys) > 1)
    group_aliases: dict[str, list[str]] = {}
    values: dict[str, str] = {}
    for digest, key in digest_owners.items():
        if key not in selected:
            continue
        canonical = selected[key]
        values[digest] = canonical
        aliases = group_aliases.setdefault(key, [])
        aliases.append(digest)
        historical = lookup[digest]
        if (
            historical != canonical
            and historical not in ambiguous_ids
            and historical not in groups.values()
        ):
            aliases.append(historical)
    return AliasLookup(
        values,
        ambiguous_ids,
        {key: list(dict.fromkeys(values)) for key, values in group_aliases.items()},
    )


def _group_update(
    raw: bytes | None,
    requested: dict[str, list[str]],
    *,
    observed_at: str | None = None,
) -> tuple[bytes, dict[str, str], AliasLookup]:
    state = _state(raw)
    if observed_at is not None:
        if not _recorded_time(observed_at):
            raise ProjectError("Obligation event requires an aware timestamp")
        if "alias_events" not in state:
            state["alias_history_recording_started_at"] = observed_at
            state["alias_history_complete"] = not any(
                state.get(field) for field in ("by_digest", "groups", "digest_aliases")
            )
            state["alias_events"] = {}
    mapping = state["by_digest"]
    aliases = state.setdefault("digest_aliases", {})
    groups = state.setdefault("groups", {})
    owners = state.setdefault("digest_groups", {})
    lookup = {**mapping, **aliases}
    occupied = set(groups.values())
    claims, ambiguous = _claims(state, requested)
    known_groups = {key for digest, key in owners.items() if digest not in ambiguous}
    known_ids = {identifier for digest, identifier in lookup.items() if digest not in ambiguous}
    known_groups.update(key for key, identifier in groups.items() if identifier in known_ids)
    id_claims: dict[str, set[str]] = {}
    for digest, keys in claims.items():
        if digest in lookup:
            id_claims.setdefault(lookup[digest], set()).update(keys)
    if ambiguous:
        state["ambiguous_digests"] = sorted(ambiguous)
        if "alias_events" in state:
            state["alias_history_complete"] = False
    for key, digests in requested.items():
        _fingerprint(key)
        for digest in digests:
            _fingerprint(digest)
        existed = key in groups
        if not existed:
            existing = sorted(
                {
                    lookup[digest]
                    for digest in digests
                    if digest in lookup
                    and digest not in ambiguous
                    and len(id_claims.get(lookup[digest], set())) == 1
                }
                - occupied,
                key=lambda value: int(value[1:]),
            )
            groups[key] = existing[0] if existing else _allocate(state)
            occupied.add(groups[key])
        identifier = groups[key]
        # A first identity establishes a group, not a deduplication. Previously
        # mapped aliases (including copies) must never be timestamped retroactively.
        has_identity = key in known_groups or any(
            digest in lookup and digest not in ambiguous for digest in digests
        )
        for digest in dict.fromkeys(digests):
            if digest not in ambiguous:
                owners[digest] = key
                if digest not in lookup:
                    aliases[digest] = identifier
                    lookup[digest] = identifier
                    if has_identity and observed_at is not None:
                        if datetime.fromisoformat(observed_at) < datetime.fromisoformat(
                            state["alias_history_recording_started_at"]
                        ):
                            raise ProjectError("Obligation event clock precedes recording start")
                        event_id = _event_id(identifier, digest)
                        state["alias_events"].setdefault(
                            event_id,
                            {
                                "kind": "canonical_alias_recorded",
                                "event_id": event_id,
                                "canonical_id": identifier,
                                "alias_id": digest,
                                "equivalence_key": key,
                                "merge_at": observed_at,
                                "observed_at": observed_at,
                            },
                        )
                    elif has_identity and "alias_events" in state:
                        # Pure legacy/test calls without a clock cannot claim coverage.
                        state["alias_history_complete"] = False
                    has_identity = True
    return (
        _encode_state(state),
        {key: groups[key] for key in requested},
        _alias_result(state, requested, ambiguous, {key: groups[key] for key in requested}),
    )


def _transaction(path: str, update: Callable[[bytes | None], bytes]) -> None:
    project = project_path(path)
    if project.suffix == ".json":

        def change(members: dict[str, bytes]) -> dict[str, bytes | None]:
            return {_MEMBER: update(members.get(_MEMBER))}

        transform_members(project, change)
        return

    # Use the same safe initialization as research-session storage; a fresh
    # project has no research-sessions directory until its first session starts.
    from sigma.research_sessions import _directory

    directory = _directory(project)
    target = directory / "obligation-ids.json"
    with project_write_lock(project):
        if target.is_symlink() or (target.exists() and not target.is_file()):
            raise ProjectError("Obligation ID state must be a regular file")
        try:
            raw = target.read_bytes() if target.exists() else None
        except OSError as exc:
            raise ProjectError("Cannot read obligation IDs") from exc
        updated = update(raw)
        if raw != updated:
            staged = _stage(directory, updated)
            try:
                os.chmod(staged, 0o600)
                os.replace(staged, target)
            finally:
                staged.unlink(missing_ok=True)


def assign_project_obligation_ids(path: str, digests: list[str]) -> dict[str, str]:
    """Allocate atomically for one project; repeated/concurrent calls reuse IDs."""
    if not digests:
        return {}
    selected: dict[str, str] = {}

    def update(raw: bytes | None) -> bytes:
        encoded, assigned = _update(raw, digests)
        selected.update(assigned)
        return encoded

    _transaction(path, update)
    return selected


def assign_project_obligation_groups(
    path: str, requested: dict[str, list[str]]
) -> tuple[dict[str, str], AliasLookup]:
    """Allocate canonical groups and expose immutable prior compact aliases."""
    if not requested:
        return {}, AliasLookup({}, set())
    selected: dict[str, str] = {}
    legacy = AliasLookup({}, set())

    def update(raw: bytes | None) -> bytes:
        encoded, groups, aliases = _group_update(
            raw, requested, observed_at=datetime.now(UTC).isoformat()
        )
        selected.update(groups)
        legacy.update(aliases)
        legacy.ambiguous_ids.update(aliases.ambiguous_ids)
        legacy.group_aliases.update(aliases.group_aliases)
        return encoded

    _transaction(path, update)
    return selected, legacy


def read_project_obligation_state(path: str) -> bytes | None:
    """Read the immutable identity/event member without creating storage."""
    project = project_path(path)
    if project.suffix == ".json":
        raw = _decode(read_bundle(project)).get(_MEMBER)
    else:
        target = project / _MEMBER
        if target.is_symlink() or target.parent.is_symlink():
            raise ProjectError("Obligation ID state must be a regular file")
        raw = read_file(project, _MEMBER) if target.exists() else None
    return raw


def read_project_obligation_groups(
    path: str, requested: dict[str, list[str]]
) -> tuple[dict[str, str], AliasLookup]:
    """Passive lookup: never allocate IDs or create missing storage."""
    return read_obligation_groups(read_project_obligation_state(path), requested)


def read_alias_events(raw: bytes | None) -> dict[str, Any]:
    """Project committed events without granting ambiguous aliases authority."""
    state = _state(raw)
    ambiguous = set(state.get("ambiguous_digests", []))
    lookup = {**state["by_digest"], **state.get("digest_aliases", {})}
    ambiguous_ids = {lookup[digest] for digest in ambiguous if digest in lookup}
    events = list(state.get("alias_events", {}).values())
    eligible = [
        row
        for row in events
        if row["alias_id"] not in ambiguous and row["canonical_id"] not in ambiguous_ids
    ]
    return {
        "events": eligible,
        "alias_history_complete": state.get("alias_history_complete") is True and not ambiguous,
        "alias_history_recording_started_at": state.get("alias_history_recording_started_at"),
        "ambiguous_alias_event_count": len(events) - len(eligible),
    }


def read_obligation_groups(
    raw: bytes | None, requested: dict[str, list[str]]
) -> tuple[dict[str, str], AliasLookup]:
    """Project-scoped immutable alias snapshot lookup for offline export/replay."""
    state = _state(raw)
    groups = state.get("groups", {})
    lookup = {**state["by_digest"], **state.get("digest_aliases", {})}
    occupied = set(groups.values())
    claims: dict[str, set[str]] = {}
    for key, digests in requested.items():
        for digest in digests:
            if digest in lookup:
                claims.setdefault(lookup[digest], set()).add(key)
    _, ambiguous = _claims(state, requested)
    found = {key: groups[key] for key in requested if key in groups}
    for key, digests in requested.items():
        if key in found:
            continue
        known = sorted(
            {
                lookup[digest]
                for digest in digests
                if digest in lookup and digest not in ambiguous and len(claims[lookup[digest]]) == 1
            }
            - occupied,
            key=lambda value: int(value[1:]),
        )
        if known:
            found[key] = known[0]
            occupied.add(known[0])
    return found, _alias_result(state, requested, ambiguous, found)


def _record_fingerprints(record: dict[str, Any]) -> list[tuple[str, str]]:
    """Include completed artifacts and saved pending work, in source order."""
    result: list[tuple[str, str]] = []

    def add(text: str, project: Any, strategy: Any, assumptions: list[str]) -> None:
        result.append(
            (
                legacy_digest(
                    text, project_id=project, strategy_id=strategy, assumptions=assumptions
                ),
                group_digest(text, strategy_id=strategy, assumptions=assumptions),
            )
        )

    for artifact in record.get("artifacts", []):
        if isinstance(artifact, dict):
            project, strategy, assumptions = note_scope(
                artifact, record.get("project_id"), record.get("strategy_id")
            )
            for note in artifact_notes(artifact):
                add(note, project, strategy, assumptions)
    branches = record.get("strategy_runs")
    branches = branches if isinstance(branches, list) else [record]
    for branch in branches:
        if not isinstance(branch, dict):
            continue
        pending = branch.get("pending_investigation")
        if not isinstance(pending, dict):
            continue
        assumptions = pending.get("assumptions")
        assumptions = (
            [value for value in assumptions if isinstance(value, str)]
            if isinstance(assumptions, list)
            else []
        )
        notes = pending.get("open_obligations")
        for note in notes if isinstance(notes, list) else []:
            if isinstance(note, str) and note.strip():
                add(note, record.get("project_id"), branch.get("strategy_id"), assumptions)
    return result


def rebase_obligation_ids(raw: bytes, pairs: list[tuple[dict[str, Any], dict[str, Any]]]) -> bytes:
    """Preserve old IDs in an independent copied namespace, not shared state."""
    state = _state(raw)
    mapping = state["by_digest"]
    aliases = state.setdefault("digest_aliases", {})
    groups = state.get("groups", {})
    lookup = {**mapping, **aliases}
    rebased_groups: dict[str, str] = {}
    rebased_keys: dict[str, str] = {}
    migrated_keys: set[str] = set()
    ambiguous = set(state.get("ambiguous_digests", []))
    for original, copied in pairs:
        old = _record_fingerprints(original)
        new = _record_fingerprints(copied)
        if len(old) != len(new):
            raise ProjectError("Cannot safely rebase ambiguous obligation observations")
        for (old_digest, old_group), (new_digest, new_group) in zip(old, new, strict=True):
            if old_digest in ambiguous:
                ambiguous.add(new_digest)
            if old_digest in lookup:
                identifier = lookup[old_digest]
                if new_digest in lookup and lookup[new_digest] != identifier:
                    raise ProjectError("Copied obligation digest collision")
                if new_digest not in lookup:
                    aliases[new_digest] = identifier
                    lookup[new_digest] = identifier
            owners = state.get("digest_groups", {})
            if old_digest in owners and old_digest not in ambiguous:
                owners[new_digest] = old_group
            if old_group in groups:
                identifier = groups[old_group]
                if new_group in rebased_groups and rebased_groups[new_group] != identifier:
                    raise ProjectError("Copied obligation equivalence collision")
                if old_group in rebased_keys and rebased_keys[old_group] != new_group:
                    raise ProjectError("Copied obligation group split")
                rebased_keys[old_group] = new_group
                rebased_groups[new_group] = identifier
                migrated_keys.add(old_group)
    for _, copied in pairs:
        for item in copied.get("prior_session_obligations", []):
            if isinstance(item, dict) and isinstance(item.get("equivalence_key"), str):
                key = item["equivalence_key"]
                if key in rebased_keys:
                    item["equivalence_key"] = rebased_keys[key]
    retained = {key: value for key, value in groups.items() if key not in migrated_keys}
    if any(key in retained and retained[key] != value for key, value in rebased_groups.items()):
        raise ProjectError("Copied obligation group collision")
    if groups:
        state["groups"] = {**retained, **rebased_groups}
    # Rebind the group reference to the copied strategy namespace. The event
    # ID, original alias digest and actual recording instant are immutable.
    for row in state.get("alias_events", {}).values():
        key = row["equivalence_key"]
        if key in rebased_keys and rebased_keys[key] != key:
            row.setdefault("original_equivalence_key", key)
            row["equivalence_key"] = rebased_keys[key]
    owners = state.get("digest_groups", {})
    if owners:
        state["digest_groups"] = {
            digest: rebased_keys.get(key, key) for digest, key in owners.items()
        }
    if ambiguous:
        state["ambiguous_digests"] = sorted(ambiguous)
    encoded = _encode_state(state)
    _state(encoded)
    return encoded
