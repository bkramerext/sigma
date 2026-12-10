"""Isolated, additive B4 settings storage. No production caller or auth mount.

The server must choose the database path and verify the owner before using
this store. No credentials, provider tokens, project data or ledger rows.
"""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sigma.provider_routing import Kind

_SCHEMA = 1


class StaleRevision(RuntimeError):
    """An independent inventory or preferences CAS failed."""


@dataclass(frozen=True)
class SavedSelection:
    revision: str
    requested: str | None
    unresolved_legacy: str | None
    last_selected: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class SavedPreference:
    revision: str
    model_id: str | None
    thinking_id: str | None


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 512:
        raise ValueError("Invalid settings identifier")
    return value


class ProviderSettings:
    """Versioned independent SQLite store; explicit transaction CAS.

    Import old explicit intent exactly once. An unresolved legacy kind is not
    Auto: future admission must block pending explicit verified selection.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        with self._write() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, _SCHEMA):
                raise ValueError("Unsupported provider settings schema")
            db.execute(
                """CREATE TABLE IF NOT EXISTS provider_selection (
                    owner TEXT PRIMARY KEY,
                    revision INTEGER NOT NULL,
                    requested TEXT,
                    unresolved_legacy TEXT,
                    last_selected TEXT NOT NULL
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
            db.execute("PRAGMA user_version = 1")

    @contextmanager
    def _write(self):
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _selection(db: sqlite3.Connection, owner: str) -> SavedSelection:
        row = db.execute(
            "SELECT revision,requested,unresolved_legacy,last_selected "
            "FROM provider_selection WHERE owner=?",
            (owner,),
        ).fetchone()
        if row is None:
            return SavedSelection("0", None, None, ())
        return SavedSelection(str(row[0]), row[1], row[2], tuple(sorted(json.loads(row[3]).items())))

    def initialize(
        self, owner: str, *, legacy_explicit_kind: Kind | None = None
    ) -> SavedSelection:
        _identifier(owner)
        if legacy_explicit_kind not in (None, "chatgpt", "chatgpt_sponsored"):
            raise ValueError("Invalid legacy selection")
        with self._write() as db:
            db.execute(
                "INSERT OR IGNORE INTO provider_selection VALUES (?,1,NULL,?,?)",
                (owner, legacy_explicit_kind, "{}"),
            )
            return self._selection(db, owner)

    def select(
        self,
        owner: str,
        *,
        expected_revision: str,
        connection_id: str | None,
        verified_connections: dict[str, Kind],
    ) -> SavedSelection:
        _identifier(owner)
        if connection_id is not None:
            _identifier(connection_id)
            if verified_connections.get(connection_id) not in (
                "chatgpt",
                "gemini",
                "chatgpt_sponsored",
            ):
                raise ValueError("Connection is not owned and authorized")
        with self._write() as db:
            current = self._selection(db, owner)
            if current.revision == "0" or current.revision != expected_revision:
                raise StaleRevision("Selection changed")
            last = dict(current.last_selected)
            if connection_id is not None:
                last[verified_connections[connection_id]] = connection_id
            db.execute(
                "UPDATE provider_selection SET revision=revision+1,requested=?,"
                "unresolved_legacy=NULL,last_selected=? WHERE owner=?",
                (connection_id, json.dumps(last, sort_keys=True), owner),
            )
            return self._selection(db, owner)

    @staticmethod
    def _preference(
        db: sqlite3.Connection, owner: str, connection_id: str
    ) -> SavedPreference:
        row = db.execute(
            "SELECT revision,model_id,thinking_id FROM provider_preferences "
            "WHERE owner=? AND connection_id=?",
            (owner, connection_id),
        ).fetchone()
        if row is None:
            return SavedPreference("0", None, None)
        return SavedPreference(str(row[0]), row[1], row[2])

    def preference(self, owner: str, connection_id: str) -> SavedPreference:
        _identifier(owner)
        _identifier(connection_id)
        with self._write() as db:
            return self._preference(db, owner, connection_id)

    def save_preference(
        self,
        owner: str,
        connection_id: str,
        *,
        expected_revision: str,
        model_id: str,
        thinking_id: str,
        verified_pairs: frozenset[tuple[str, str]],
        verified_connections: frozenset[str],
    ) -> SavedPreference:
        for value in (owner, connection_id, model_id, thinking_id):
            _identifier(value)
        if (
            connection_id not in verified_connections
            or (model_id, thinking_id) not in verified_pairs
        ):
            raise ValueError("Model preference is not verified available")
        with self._write() as db:
            current = self._preference(db, owner, connection_id)
            if current.revision != expected_revision:
                raise StaleRevision("Model preference changed")
            db.execute(
                "INSERT INTO provider_preferences VALUES (?,?,1,?,?) "
                "ON CONFLICT(owner,connection_id) DO UPDATE SET revision=revision+1,"
                "model_id=excluded.model_id,thinking_id=excluded.thinking_id",
                (owner, connection_id, model_id, thinking_id),
            )
            return self._preference(db, owner, connection_id)
