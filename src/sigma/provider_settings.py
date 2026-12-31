"""Isolated, additive B4 settings storage. No production caller or auth mount.

The server must choose the database path and verify the owner before using
this store. No credentials, provider tokens, project data or ledger rows.
"""

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sigma.provider_routing import (
    CatalogScope,
    Kind,
    ModelEvidence,
    ReviewedCapability,
    validate_choice,
)
from sigma.reasoning_modes import ReasoningMode

_SCHEMA = 8
_APPLICATION_ID = 0x53475052
_MAX_OWNER_RECEIPTS = 4096
PMTSlot = Literal["primary", "secondary"]


class SecondaryUnconfiguredError(ValueError):
    """Raised when a swap is requested without a configured Secondary slot."""


@dataclass(frozen=True)
class SavedSelection:
    revision: str
    requested: str | None
    unresolved_legacy: str | None
    last_selected: tuple[tuple[str, str], ...]
    model_selection_enabled: bool = True


@dataclass(frozen=True)
class SavedPreference:
    revision: str
    model_id: str | None
    thinking_id: str | None
    mode_id: ReasoningMode = "standard"
    # None retains legacy exact-Mode intent; bool is the new opportunistic preference.
    prefer_pro: bool | None = None


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError("Invalid settings identifier")
    return value


class ProviderSettings:
    """Versioned independent SQLite store; explicit transaction CAS.

    Import old explicit intent exactly once. An unresolved legacy kind is not
    Auto: future admission must block pending explicit verified selection.
    """

    def __init__(self, path: Path, *, explicit_only: bool = False) -> None:
        self._path = path
        self.explicit_only = explicit_only
        self._identity: str | None = None
        with self._write() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            app_id = db.execute("PRAGMA application_id").fetchone()[0]
            tables = {
                row[0]
                for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            expected = {"provider_selection", "provider_preferences"}
            if version in (2, 3, 4, 5, 6, 7, 8):
                expected.add("provider_mutations")
            if version in (5, 6, 7, 8):
                expected.add("provider_store_identity")
            if version >= 6:
                expected.add("provider_secondary_preferences")
            if (
                app_id not in (0, _APPLICATION_ID)
                or version not in (0, 1, 2, 3, 4, 5, 6, 7, _SCHEMA)
                or tables != (expected if version else set())
            ):
                raise ValueError("Database is not an isolated provider settings store")
            # Only the migration that first introduced this column is valid.
            # A file merely tagged as v8 without both columns is incompatible;
            # never overwrite it or silently manufacture its saved intent.
            if version == 8:
                for table in ("provider_preferences", "provider_secondary_preferences"):
                    columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
                    if not {"mode_id", "prefer_pro"} <= columns:
                        raise ValueError("Incomplete provider settings schema 8")
            db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            db.execute(
                """CREATE TABLE IF NOT EXISTS provider_selection (
                    owner TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    requested TEXT,
                    unresolved_legacy TEXT,
                    last_selected TEXT NOT NULL,
                    model_selection_enabled INTEGER NOT NULL DEFAULT 1
                        CHECK(model_selection_enabled IN (0,1))
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS provider_preferences (
                    owner TEXT NOT NULL,
                    connection_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    model_id TEXT NOT NULL,
                    thinking_id TEXT NOT NULL,
                    PRIMARY KEY(owner, connection_id)
                )"""
            )
            db.execute(
                """CREATE TABLE IF NOT EXISTS provider_mutations (
                    owner TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    session_generation TEXT NOT NULL,
                    digest TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('applied','rejected')),
                    revision TEXT,
                    error_code TEXT,
                    staged_binding TEXT,
                    staged_connection TEXT,
                    PRIMARY KEY(owner, operation_id)
                )"""
            )
            if version in (1, 2):
                db.execute(
                    "ALTER TABLE provider_selection ADD COLUMN model_selection_enabled "
                    "INTEGER NOT NULL DEFAULT 1 CHECK(model_selection_enabled IN (0,1))"
                )
            if version in (2, 3):
                db.execute("ALTER TABLE provider_mutations ADD COLUMN staged_binding TEXT")
                db.execute("ALTER TABLE provider_mutations ADD COLUMN staged_connection TEXT")
            if version < 5:
                db.execute(
                    "CREATE TABLE provider_store_identity ("
                    "singleton INTEGER PRIMARY KEY CHECK(singleton=1), identity TEXT NOT NULL)"
                )
                db.execute(
                    "INSERT INTO provider_store_identity VALUES (1,?)", (secrets.token_hex(32),)
                )
            if version < 6:
                db.execute("ALTER TABLE provider_selection ADD COLUMN secondary_requested TEXT")
                db.execute(
                    "ALTER TABLE provider_selection ADD COLUMN secondary_last_selected "
                    "TEXT NOT NULL DEFAULT '{}'"
                )
                db.execute(
                    """CREATE TABLE provider_secondary_preferences (
                        owner TEXT NOT NULL,
                        connection_id TEXT NOT NULL,
                        revision INTEGER NOT NULL,
                        model_id TEXT NOT NULL,
                        thinking_id TEXT NOT NULL,
                        PRIMARY KEY(owner, connection_id)
                    )"""
                )
            if version < 7:
                for table in ("provider_preferences", "provider_secondary_preferences"):
                    db.execute(
                        f"ALTER TABLE {table} ADD COLUMN mode_id TEXT NOT NULL "
                        "DEFAULT 'standard' CHECK(mode_id IN ('standard','pro'))"
                    )
            if version < 8:
                for table in ("provider_preferences", "provider_secondary_preferences"):
                    db.execute(
                        f"ALTER TABLE {table} ADD COLUMN prefer_pro INTEGER "
                        "CHECK(prefer_pro IS NULL OR prefer_pro IN (0,1))"
                    )
            self._identity = self._read_identity(db)
            db.execute(f"PRAGMA user_version = {_SCHEMA}")

    @staticmethod
    def _read_identity(db: sqlite3.Connection) -> str:
        row = db.execute(
            "SELECT identity FROM provider_store_identity WHERE singleton=1"
        ).fetchone()
        if row is None or not isinstance(row[0], str) or len(row[0]) != 64:
            raise ValueError("Provider settings identity unavailable")
        return row[0]

    def identity(self) -> str:
        with self._write() as db:
            return self._read_identity(db)

    @contextmanager
    def _write(self):
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            if self._identity is not None and self._read_identity(db) != self._identity:
                raise ValueError("Provider settings store changed")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _selection(db: sqlite3.Connection, owner: str, slot: PMTSlot = "primary") -> SavedSelection:
        if slot == "primary":
            columns = "requested,unresolved_legacy,last_selected"
        elif slot == "secondary":
            columns = "secondary_requested,NULL,secondary_last_selected"
        else:
            raise ValueError("Invalid PMT slot")
        row = db.execute(
            f"SELECT revision,{columns},model_selection_enabled FROM provider_selection WHERE owner=?",
            (owner,),
        ).fetchone()
        if row is None:
            return SavedSelection("0", None, None, ())
        return SavedSelection(
            str(row[0]), row[1], row[2], tuple(sorted(json.loads(row[3]).items())), bool(row[4])
        )

    def initialize(self, owner: str, *, legacy_explicit_kind: Kind | None = None) -> SavedSelection:
        _identifier(owner)
        if legacy_explicit_kind not in (None, "chatgpt", "chatgpt_sponsored"):
            raise ValueError("Invalid legacy selection")
        with self._write() as db:
            db.execute(
                "INSERT OR IGNORE INTO provider_selection "
                "(owner,revision,requested,unresolved_legacy,last_selected) VALUES (?,1,NULL,?,?)",
                (owner, legacy_explicit_kind, "{}"),
            )
            return self._selection(db, owner)

    def selection(self, owner: str, *, slot: PMTSlot = "primary") -> SavedSelection:
        _identifier(owner)
        with self._write() as db:
            return self._selection(db, owner, slot)

    @staticmethod
    def _preference_table(slot: PMTSlot) -> str:
        if slot == "primary":
            return "provider_preferences"
        if slot == "secondary":
            return "provider_secondary_preferences"
        raise ValueError("Invalid PMT slot")

    @classmethod
    def _preference(
        cls, db: sqlite3.Connection, owner: str, connection_id: str, slot: PMTSlot = "primary"
    ) -> SavedPreference:
        table = cls._preference_table(slot)
        row = db.execute(
            f"SELECT revision,model_id,thinking_id,mode_id,prefer_pro FROM {table} WHERE owner=? AND connection_id=?",
            (owner, connection_id),
        ).fetchone()
        if row is None:
            return SavedPreference("0", None, None)
        return SavedPreference(
            str(row[0]), row[1], row[2], row[3], None if row[4] is None else bool(row[4])
        )

    def preference(
        self, owner: str, connection_id: str, *, slot: PMTSlot = "primary"
    ) -> SavedPreference:
        _identifier(owner)
        _identifier(connection_id)
        with self._write() as db:
            return self._preference(db, owner, connection_id, slot)

    @classmethod
    def _save_preference(
        cls,
        db: sqlite3.Connection,
        owner: str,
        connection_id: str,
        model_id: str,
        thinking_id: str,
        slot: PMTSlot,
        mode_id: ReasoningMode = "standard",
        prefer_pro: bool | None = None,
    ) -> SavedPreference:
        table = cls._preference_table(slot)
        db.execute(
            f"INSERT INTO {table} (owner,connection_id,revision,model_id,thinking_id,mode_id,prefer_pro) "
            "VALUES (?,?,1,?,?,?,?) "
            "ON CONFLICT(owner,connection_id) DO UPDATE SET revision=revision+1,"
            "model_id=excluded.model_id,thinking_id=excluded.thinking_id,mode_id=excluded.mode_id,"
            "prefer_pro=excluded.prefer_pro",
            (owner, connection_id, model_id, thinking_id, mode_id, prefer_pro),
        )
        return cls._preference(db, owner, connection_id, slot)

    @contextmanager
    def disconnect_revision_fence(self, owner: str, expected_revision: str):
        """Hold inventory intent stable during a connection-scoped local removal."""
        _identifier(owner)
        _identifier(expected_revision)
        with self._write() as db:
            selection = self._selection(db, owner)
            yield selection.revision != "0" and selection.revision == expected_revision

    @contextmanager
    def dispatch_fence(
        self,
        owner: str,
        connection_id: str,
        selection_revision: str,
        preference_revision: str,
        model: str,
        effort: str,
        *,
        mode_id: ReasoningMode = "standard",
        auto_authorized: Callable[[], bool] | None = None,
        auto_selection: Callable[[SavedSelection], bool] | None = None,
        slot: PMTSlot = "primary",
        require_secondary_absent: bool = False,
    ):
        """Hold the exact resolved slot stable through the durable dispatch claim."""
        with self._write() as db:
            selection = self._selection(db, owner, slot)
            preference = self._preference(db, owner, connection_id, slot)
            if (
                selection.revision != selection_revision
                or selection.revision == "0"
                or not selection.model_selection_enabled
                or (slot == "secondary" and selection.requested != connection_id)
                or (
                    require_secondary_absent
                    and (
                        slot != "primary"
                        or self._selection(db, owner, "secondary").requested is not None
                    )
                )
                or (self.explicit_only and selection.requested != connection_id)
                or selection.unresolved_legacy is not None
                or selection.requested not in (None, connection_id)
                or (
                    selection.requested is None
                    and auto_authorized is not None
                    and not auto_authorized()
                )
                or (
                    selection.requested is None
                    and auto_selection is not None
                    and not auto_selection(selection)
                )
                or preference.revision != preference_revision
                or preference.model_id != model
                or preference.thinking_id != effort
                or preference.mode_id != mode_id
            ):
                raise ValueError("Saved provider selection changed.")
            yield

    @staticmethod
    def _receipt(db: sqlite3.Connection, owner: str, operation_id: str):
        return db.execute(
            "SELECT session_generation,digest,status,revision,error_code,"
            "staged_binding,staged_connection FROM provider_mutations "
            "WHERE owner=? AND operation_id=?",
            (owner, operation_id),
        ).fetchone()

    def operation_status(self, owner: str, session_generation: str, operation_id: str) -> dict:
        for value in (owner, session_generation, operation_id):
            _identifier(value)
        with self._write() as db:
            row = self._receipt(db, owner, operation_id)
            if row is None or row[0] != session_generation:
                return {"operation_id": operation_id, "status": "unknown"}
            return self._public_receipt(operation_id, row)

    def staged_status(
        self,
        owner: str,
        session_generation: str,
        operation_id: str,
        binding: str,
        *,
        expected_identity: str | None = None,
    ) -> dict:
        """Resolve a staged transaction only with its exact server-computed identity."""
        for value in (owner, session_generation, operation_id, binding):
            _identifier(value)
        with self._write() as db:
            if expected_identity is not None and self._read_identity(db) != expected_identity:
                raise ValueError("Provider settings identity changed")
            row = self._receipt(db, owner, operation_id)
            if row is None:
                return {"operation_id": operation_id, "status": "unknown"}
            if row[0] != session_generation or row[5] != binding:
                raise ValueError("Conflicting staged operation identity")
            return self._public_receipt(operation_id, row)

    def reject_staged_catalog(
        self, owner: str, session_generation: str, operation_id: str, binding: str
    ) -> dict:
        """Settle a proven pre-prepare catalog rejection without selecting a payer."""
        for value in (owner, session_generation, operation_id, binding):
            _identifier(value)
        if not self.explicit_only:
            raise ValueError("Invalid staged provider selection")
        with self._write() as db:
            previous = self._receipt(db, owner, operation_id)
            if previous is not None:
                if previous[0] != session_generation or previous[5] != binding:
                    raise ValueError("Conflicting staged operation identity")
                return self._public_receipt(operation_id, previous)
            if (
                db.execute(
                    "SELECT COUNT(*) FROM provider_mutations WHERE owner=?", (owner,)
                ).fetchone()[0]
                >= _MAX_OWNER_RECEIPTS
            ):
                raise RuntimeError("Provider operation receipt capacity reached.")
            digest = hashlib.sha256(("staged-catalog-rejected:" + binding).encode()).hexdigest()
            row = (
                session_generation,
                digest,
                "rejected",
                None,
                "catalog_unavailable",
                binding,
                None,
            )
            db.execute(
                "INSERT INTO provider_mutations VALUES (?,?,?,?,?,?,?,?,?)",
                (owner, operation_id, *row),
            )
            return self._public_receipt(operation_id, row)

    @staticmethod
    def _public_receipt(operation_id: str, row) -> dict:
        receipt = {"operation_id": operation_id, "status": row[2]}
        if row[3] is not None:
            receipt["revision"] = row[3]
        if row[4] is not None:
            receipt["error_code"] = row[4]
        if row[6] is not None and row[2] == "applied":
            receipt["connection_id"] = row[6]
        return receipt

    def mutate(
        self,
        owner: str,
        session_generation: str,
        operation_id: str,
        *,
        action: Literal["select", "preference"],
        expected_revision: str,
        connection_id: str | None,
        verified_connections: dict[str, Kind],
        model_id: str | None = None,
        thinking_id: str | None = None,
        mode_id: ReasoningMode | None = None,
        prefer_pro: bool | None = None,
        transport_mode: str | None = None,
        current_scope: CatalogScope | None = None,
        capability: ReviewedCapability | None = None,
        evidence: ModelEvidence | None = None,
        require_streaming: bool = False,
        model_selection_enabled: bool = True,
        staged_binding: str | None = None,
        slot: PMTSlot = "primary",
        expected_selection_revision: str | None = None,
        staged_direct_key_baseline: str | None = None,
    ) -> dict:
        """Atomic settings change + receipt, not a network operation.

        Owner/session and availability inputs must be freshly established by
        the future trusted router. A missing receipt is never proof of failure.
        Conflicting reuse is a protocol error, not a new mutation.
        """
        for value in (owner, session_generation, operation_id, expected_revision):
            _identifier(value)
        for optional in (connection_id, model_id, thinking_id, expected_selection_revision):
            if optional is not None:
                _identifier(optional)
        if action not in ("select", "preference"):
            raise ValueError("Invalid mutation")
        self._preference_table(slot)  # Validate before reading or writing receipts.
        if type(model_selection_enabled) is not bool:
            raise ValueError("Invalid model selection state")
        if mode_id not in (None, "standard", "pro"):
            raise ValueError("Invalid reasoning Mode")
        if prefer_pro is not None and (type(prefer_pro) is not bool or mode_id is not None):
            raise ValueError("Invalid Pro preference")
        payload = [action, expected_revision, connection_id, model_id, thinking_id]
        # Legacy omitted-Mode (Standard) receipts keep their exact digest.
        # An explicit Mode choice is distinct from a legacy request, which
        # must not reset a saved Pro choice.
        if mode_id is not None:
            payload.extend(("mode", mode_id))
        if prefer_pro is not None:
            payload.extend(("prefer_pro", prefer_pro))
        # Preserve old Primary operation receipts across schema migration.
        if slot != "primary":
            payload.extend(("slot", slot))
        if expected_selection_revision is not None:
            if action != "preference":
                raise ValueError("Selection revision is only valid for a preference mutation")
            payload.extend(("selection_revision", expected_selection_revision))
        if not model_selection_enabled:
            payload.append(False)
        if staged_binding is not None:
            _identifier(staged_binding)
            if (
                not self.explicit_only
                or action != "select"
                or not model_selection_enabled
                or connection_id is None
                or verified_connections.get(connection_id) not in ("gemini", "chatgpt")
            ):
                raise ValueError("Invalid staged provider selection")
            payload.extend(("staged", staged_binding))
        if staged_direct_key_baseline is not None:
            _identifier(staged_direct_key_baseline)
            if (
                staged_binding is None
                or connection_id is None
                or verified_connections.get(connection_id) != "chatgpt"
                or model_id is None
                or thinking_id is None
            ):
                raise ValueError("Invalid staged direct-key selection")
            payload.extend(("direct_key_baseline", staged_direct_key_baseline))
        digest = hashlib.sha256(
            json.dumps(
                payload,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        with self._write() as db:
            previous = self._receipt(db, owner, operation_id)
            if previous is not None:
                if previous[:2] != (session_generation, digest):
                    raise ValueError("Conflicting operation identity")
                return self._public_receipt(operation_id, previous)
            if (
                db.execute(
                    "SELECT COUNT(*) FROM provider_mutations WHERE owner=?", (owner,)
                ).fetchone()[0]
                >= _MAX_OWNER_RECEIPTS
            ):
                # Never evict an ID that a delayed client can still replay.
                # A future cleanup must prove retirement of its session epoch.
                raise RuntimeError("Provider operation receipt capacity reached.")
            error = None
            revision = None
            if action == "select":
                current = self._selection(db, owner, slot)
                baseline_changed = False
                if staged_direct_key_baseline is not None:
                    from sigma.provider_key_draft import _baseline
                    from sigma.provider_workspace_operations import semantic_digest

                    assert connection_id is not None
                    baseline_changed = (
                        semantic_digest(_baseline(db, self, owner, connection_id))
                        != staged_direct_key_baseline
                    )
                if (
                    current.revision == "0"
                    or current.revision != expected_revision
                    or baseline_changed
                ):
                    error = "stale_revision"
                elif (
                    (
                        (model_id is not None or thinking_id is not None)
                        and (staged_binding is None or model_id is None or thinking_id is None)
                    )
                    or mode_id is not None
                    or prefer_pro is not None
                    or (not model_selection_enabled and connection_id is not None)
                    or (
                        slot == "secondary"
                        and (not model_selection_enabled or not current.model_selection_enabled)
                    )
                    or (
                        slot == "primary"
                        and self.explicit_only
                        and model_selection_enabled
                        and connection_id is None
                    )
                ):
                    error = "invalid_selection"
                elif connection_id is not None and verified_connections.get(connection_id) not in (
                    "chatgpt",
                    "gemini",
                    "chatgpt_sponsored",
                    "gateway",
                ):
                    error = "connection_unavailable"
                elif slot == "secondary":
                    last = dict(current.last_selected)
                    if connection_id is not None:
                        last[verified_connections[connection_id]] = connection_id
                    db.execute(
                        "UPDATE provider_selection SET revision=revision+1,"
                        "secondary_requested=?,secondary_last_selected=? WHERE owner=?",
                        (connection_id, json.dumps(last, sort_keys=True), owner),
                    )
                    revision = self._selection(db, owner, slot).revision
                elif not model_selection_enabled:
                    db.execute(
                        "UPDATE provider_selection SET revision=revision+1,"
                        "model_selection_enabled=0 WHERE owner=?",
                        (owner,),
                    )
                    revision = self._selection(db, owner).revision
                else:
                    last = dict(current.last_selected)
                    if connection_id is not None:
                        last[verified_connections[connection_id]] = connection_id
                    db.execute(
                        "UPDATE provider_selection SET revision=revision+1,requested=?,"
                        "unresolved_legacy=NULL,last_selected=?,model_selection_enabled=1 WHERE owner=?",
                        (connection_id, json.dumps(last, sort_keys=True), owner),
                    )
                    revision = self._selection(db, owner).revision
            elif (
                not model_selection_enabled
                or not self._selection(db, owner).model_selection_enabled
                or connection_id is None
                or model_id is None
                or thinking_id is None
                or connection_id not in verified_connections
                or current_scope is None
                or current_scope.owner != owner
                or current_scope.connection_id != connection_id
                or current_scope.family
                != (
                    "vertex"
                    if verified_connections[connection_id] == "gemini"
                    else "gateway"
                    if verified_connections[connection_id] == "gateway"
                    else "openai"
                )
                or capability is None
                or evidence is None
            ):
                error = "preference_unavailable"
            else:
                chosen_mode = mode_id or "standard"
                try:
                    validate_choice(
                        capability,
                        evidence,
                        model_id,
                        thinking_id,
                        scope=current_scope,
                        require_streaming=require_streaming,
                        mode_id=chosen_mode,
                        transport_mode=transport_mode,
                    )
                except ValueError:
                    error = "preference_unavailable"
                current_pref = self._preference(db, owner, connection_id, slot)
                # Old exact-Pro selections remain strict until an explicit,
                # revision-fenced opt-in/out of the new preference policy.
                if current_pref.mode_id == "pro" and (
                    (mode_id is None and prefer_pro is None) or expected_selection_revision is None
                ):
                    error = "preference_unavailable"
                if prefer_pro is not None and (
                    verified_connections[connection_id] not in ("chatgpt", "chatgpt_sponsored")
                    or expected_selection_revision is None
                ):
                    error = "preference_unavailable"
                # A legacy client must not overwrite a new checked policy.
                if current_pref.prefer_pro is True and prefer_pro is None:
                    error = "preference_unavailable"
                if chosen_mode == "pro" and (
                    verified_connections[connection_id] != "chatgpt_sponsored"
                    or expected_selection_revision is None
                ):
                    error = "preference_unavailable"
                selected = self._selection(db, owner, slot)
                if current_pref.revision != expected_revision or (
                    expected_selection_revision is not None
                    and (
                        selected.revision != expected_selection_revision
                        or selected.requested != connection_id
                    )
                ):
                    error = "stale_revision"
                if error is None:
                    revision = self._save_preference(
                        db,
                        owner,
                        connection_id,
                        model_id,
                        thinking_id,
                        slot,
                        chosen_mode,
                        prefer_pro,
                    ).revision
                    if expected_selection_revision is not None:
                        # Slot-aware UI saves also invalidate the owner-wide
                        # view so both pills and open dialogs reload. Keep
                        # old unfenced Primary callers' receipt semantics.
                        db.execute(
                            "UPDATE provider_selection SET revision=revision+1 WHERE owner=?",
                            (owner,),
                        )
            if (
                error is None
                and action == "select"
                and staged_binding is not None
                and model_id is not None
                and thinking_id is not None
            ):
                assert connection_id is not None
                current_pref = self._preference(db, owner, connection_id, slot)
                self._save_preference(
                    db,
                    owner,
                    connection_id,
                    model_id,
                    thinking_id,
                    slot,
                    "standard",
                    current_pref.prefer_pro,
                )
            status = "rejected" if error is not None else "applied"
            staged_connection = connection_id if staged_binding is not None else None
            row = (
                session_generation,
                digest,
                status,
                revision,
                error,
                staged_binding,
                staged_connection,
            )
            db.execute(
                "INSERT INTO provider_mutations VALUES (?,?,?,?,?,?,?,?,?)",
                (owner, operation_id, *row),
            )
            return self._public_receipt(operation_id, row)

    def promote_secondary(
        self,
        owner: str,
        *,
        expected_revision: str,
        expected_primary_id: str | None,
        primary_preference_revision: str,
        secondary_connection_id: str,
        secondary_preference_revision: str,
        verified_kind: Kind,
        verified_mode: ReasoningMode,
    ) -> bool:
        """Atomically move a verified Secondary PMT into an unusable Primary.

        The caller verifies the old Primary is unusable and independently
        attests the exact Secondary model/Thinking/Mode and connection authorization.
        CAS prevents overwriting concurrent owner changes or model rotations.
        """
        for value in (
            owner,
            expected_revision,
            primary_preference_revision,
            secondary_connection_id,
            secondary_preference_revision,
        ):
            _identifier(value)
        if expected_primary_id is not None:
            _identifier(expected_primary_id)
        if verified_kind not in ("chatgpt", "chatgpt_sponsored", "gemini"):
            raise ValueError("Invalid verified provider kind.")
        if verified_mode not in ("standard", "pro"):
            raise ValueError("Invalid verified reasoning mode.")
        if verified_mode == "pro" and verified_kind != "chatgpt_sponsored":
            return False
        with self._write() as db:
            primary = self._selection(db, owner, "primary")
            secondary = self._selection(db, owner, "secondary")
            current_primary_pref = (
                self._preference(db, owner, primary.requested, "primary").revision
                if primary.requested is not None
                else "0"
            )
            if (
                not primary.model_selection_enabled
                or primary.unresolved_legacy is not None
                or current_primary_pref != primary_preference_revision
                or primary.revision != expected_revision
                or primary.requested != expected_primary_id
                or secondary.requested != secondary_connection_id
                or secondary.revision != expected_revision
            ):
                return False
            pair = self._preference(db, owner, secondary_connection_id, "secondary")
            if (
                pair.revision != secondary_preference_revision
                or pair.mode_id != verified_mode
                or pair.model_id is None
                or pair.thinking_id is None
            ):
                return False
            self._save_preference(
                db,
                owner,
                secondary_connection_id,
                pair.model_id,
                pair.thinking_id,
                "primary",
                pair.mode_id,
                pair.prefer_pro,
            )
            last = dict(primary.last_selected)
            last[verified_kind] = secondary_connection_id
            db.execute(
                "UPDATE provider_selection SET revision=revision+1,requested=?,"
                "unresolved_legacy=NULL,last_selected=?,secondary_requested=NULL,"
                "secondary_last_selected='{}' WHERE owner=?",
                (secondary_connection_id, json.dumps(last, sort_keys=True), owner),
            )
            return True

    def swap(
        self,
        owner: str,
        session_generation: str,
        operation_id: str,
        *,
        expected_revision: str,
        primary_connection_id: str,
        secondary_connection_id: str,
        primary_preference_revision: str,
        secondary_preference_revision: str,
        verified_connections: dict[str, Kind],
    ) -> dict:
        """Move both complete saved PMTs in one CAS and one durable receipt.

        The caller verifies both catalog pairs before admission; this store
        neither discovers credentials nor grants funding. Each subsequent
        physical attempt still requires its own live authorization.
        """
        for value in (
            owner,
            session_generation,
            operation_id,
            expected_revision,
            primary_connection_id,
            secondary_connection_id,
            primary_preference_revision,
            secondary_preference_revision,
        ):
            _identifier(value)
        digest = hashlib.sha256(
            json.dumps(
                [
                    "swap",
                    expected_revision,
                    primary_connection_id,
                    secondary_connection_id,
                    primary_preference_revision,
                    secondary_preference_revision,
                ],
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        with self._write() as db:
            previous = self._receipt(db, owner, operation_id)
            if previous is not None:
                if previous[:2] != (session_generation, digest):
                    raise ValueError("Conflicting operation identity")
                return self._public_receipt(operation_id, previous)
            if (
                db.execute(
                    "SELECT COUNT(*) FROM provider_mutations WHERE owner=?", (owner,)
                ).fetchone()[0]
                >= _MAX_OWNER_RECEIPTS
            ):
                raise RuntimeError("Provider operation receipt capacity reached.")
            primary = self._selection(db, owner, "primary")
            secondary = self._selection(db, owner, "secondary")
            # This operator-prohibited case is not a rejected mutation: it
            # must leave no state change, revision bump, or durable receipt.
            if secondary.requested is None:
                raise SecondaryUnconfiguredError("Secondary is unconfigured.")
            first = self._preference(db, owner, primary_connection_id, "primary")
            second = self._preference(db, owner, secondary_connection_id, "secondary")
            error = None
            revision = None
            primary_kind = verified_connections.get(primary_connection_id)
            secondary_kind = verified_connections.get(secondary_connection_id)
            if (
                primary.revision == "0"
                or primary.revision != expected_revision
                or primary.requested != primary_connection_id
                or secondary.requested != secondary_connection_id
                or first.revision != primary_preference_revision
                or second.revision != secondary_preference_revision
            ):
                error = "stale_revision"
            elif (
                not primary.model_selection_enabled
                or primary.unresolved_legacy is not None
                or primary_kind not in ("chatgpt", "chatgpt_sponsored", "gemini", "gateway")
                or secondary_kind not in ("chatgpt", "chatgpt_sponsored", "gemini", "gateway")
                or first.model_id is None
                or first.thinking_id is None
                or second.model_id is None
                or second.thinking_id is None
            ):
                error = "preference_unavailable"
            else:
                self._save_preference(
                    db,
                    owner,
                    secondary_connection_id,
                    second.model_id,
                    second.thinking_id,
                    "primary",
                    second.mode_id,
                    second.prefer_pro,
                )
                self._save_preference(
                    db,
                    owner,
                    primary_connection_id,
                    first.model_id,
                    first.thinking_id,
                    "secondary",
                    first.mode_id,
                    first.prefer_pro,
                )
                assert primary_kind is not None and secondary_kind is not None
                primary_last = dict(primary.last_selected)
                secondary_last = dict(secondary.last_selected)
                primary_last[secondary_kind] = secondary_connection_id
                secondary_last[primary_kind] = primary_connection_id
                db.execute(
                    "UPDATE provider_selection SET revision=revision+1,requested=?,"
                    "secondary_requested=?,last_selected=?,secondary_last_selected=? WHERE owner=?",
                    (
                        secondary_connection_id,
                        primary_connection_id,
                        json.dumps(primary_last, sort_keys=True),
                        json.dumps(secondary_last, sort_keys=True),
                        owner,
                    ),
                )
                revision = self._selection(db, owner).revision
            row = (
                session_generation,
                digest,
                "rejected" if error is not None else "applied",
                revision,
                error,
                None,
                None,
            )
            db.execute(
                "INSERT INTO provider_mutations VALUES (?,?,?,?,?,?,?,?,?)",
                (owner, operation_id, *row),
            )
            return self._public_receipt(operation_id, row)
