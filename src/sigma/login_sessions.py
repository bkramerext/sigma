"""Server-owned SIGMA login timestamps and bounded hash-only credential rotation.

The existing sessions.token_hash remains the stable selector hash. Initially
the random selector is also the bearer credential; after rotation it requires
a separate proof cookie whose name is scoped to that selector. Renewing the
proof cannot overwrite a newer account's selector cookie.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3

LEGACY_SECONDS = 8 * 60 * 60
ABSOLUTE_SECONDS = 30 * 24 * 60 * 60
IDLE_SECONDS = 7 * 24 * 60 * 60
SHORT_IDLE_SECONDS = 60 * 60
ROTATION_SECONDS = 24 * 60 * 60
ROTATION_GRACE_SECONDS = 120
ADMIN_FRESH_SECONDS = 15 * 60


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def initialize(db: sqlite3.Connection) -> None:
    """Add member-session fields without extending legacy or guest credentials."""
    db.execute("BEGIN IMMEDIATE")
    columns = {row["name"] for row in db.execute("PRAGMA table_info(sessions)")}
    for name, kind in (
        ("created_at", "INTEGER"),
        ("last_activity_at", "INTEGER"),
        ("rotated_at", "INTEGER"),
        ("proof_hash", "TEXT"),
        ("previous_proof_hash", "TEXT"),
        ("previous_until", "INTEGER"),
        ("rotation_key", "TEXT"),
    ):
        if name not in columns:
            db.execute(f"ALTER TABLE sessions ADD COLUMN {name} {kind}")
    db.execute(
        "CREATE TABLE IF NOT EXISTS login_inactivity_preferences ("
        "subject TEXT PRIMARY KEY, short_idle INTEGER NOT NULL DEFAULT 0 "
        "CHECK(short_idle IN (0,1)))"
    )
    db.execute("CREATE INDEX IF NOT EXISTS login_sessions_subject ON sessions(subject)")
    db.execute("CREATE INDEX IF NOT EXISTS login_sessions_expiry ON sessions(expires_at)")
    db.commit()


def short_idle(db: sqlite3.Connection, subject: str) -> bool:
    row = db.execute(
        "SELECT short_idle FROM login_inactivity_preferences WHERE subject=?", (subject,)
    ).fetchone()
    return bool(row["short_idle"]) if row else False


def set_short_idle(db: sqlite3.Connection, subject: str, enabled: bool, now: int) -> None:
    if type(enabled) is not bool:
        raise ValueError("Inactivity preference must be a boolean.")
    # Retire expired sessions under the old policy before relaxing it.
    prune_subject(db, subject, now)
    db.execute(
        "INSERT INTO login_inactivity_preferences(subject,short_idle) VALUES(?,?) "
        "ON CONFLICT(subject) DO UPDATE SET short_idle=excluded.short_idle",
        (subject, int(enabled)),
    )
    prune_subject(db, subject, now)
    if enabled:
        # Unconverted eight-hour cookies have no trustworthy idle history.
        # The current authenticated action is migrated separately; other
        # legacy cookies must sign in again rather than bypass the short limit.
        db.execute("DELETE FROM sessions WHERE subject=? AND created_at IS NULL", (subject,))


def prune_subject(db: sqlite3.Connection, subject: str, now: int) -> None:
    db.execute(
        "DELETE FROM sessions WHERE subject=? AND (expires_at<=? OR "
        "(created_at IS NOT NULL AND last_activity_at<=?))",
        (subject, now, now - idle_seconds(db, subject)),
    )


def idle_seconds(db: sqlite3.Connection, subject: str) -> int:
    return SHORT_IDLE_SECONDS if short_idle(db, subject) else IDLE_SECONDS


def parts(raw: str) -> tuple[str, str]:
    selector, separator, proof = raw.partition(".")
    return selector, proof if separator else selector


def selector_hash(raw: str) -> str:
    return digest(parts(raw)[0])


def issue(
    db: sqlite3.Connection,
    raw: str,
    subject: str,
    email: str,
    now: int,
    *,
    persistent: bool,
    inherited: sqlite3.Row | None = None,
) -> int:
    """Issue a new selector; adoption never restarts the absolute or idle clock."""
    if inherited is not None:
        expires = inherited["expires_at"]
        created = inherited["created_at"]
        last_activity = inherited["last_activity_at"]
    elif persistent:
        expires = now + ABSOLUTE_SECONDS
        created = last_activity = now
    else:
        expires = now + LEGACY_SECONDS
        created = last_activity = None
    db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
    prune_subject(db, subject, now)
    token = digest(raw)
    db.execute(
        "INSERT INTO sessions(token_hash,subject,email,expires_at,created_at,"
        "last_activity_at,rotated_at,proof_hash,rotation_key) VALUES(?,?,?,?,?,?,?,?,?)",
        (
            token,
            subject,
            email,
            expires,
            created,
            last_activity,
            now if created is not None else None,
            token if created is not None else None,
            secrets.token_hex(32) if created is not None else None,
        ),
    )
    return expires


def expiry(db: sqlite3.Connection, row: sqlite3.Row) -> int:
    last = row["last_activity_at"]
    if row["created_at"] is None or last is None:
        return row["expires_at"]
    return min(row["expires_at"], last + idle_seconds(db, row["subject"]))


def lookup(
    db: sqlite3.Connection, raw: str, now: int, *, verify_proof: bool = True
) -> sqlite3.Row | None:
    if not raw or len(raw) > 128:
        return None
    selector, proof = parts(raw)
    if not selector or not proof or "." in proof:
        return None
    row = db.execute("SELECT * FROM sessions WHERE token_hash=?", (digest(selector),)).fetchone()
    if row is None or expiry(db, row) <= now:
        return None
    if not verify_proof:
        # Only internal revalidation of an already admitted live connection.
        # Never use this mode for an inbound request or new connection.
        return row
    supplied = digest(proof)
    current = row["proof_hash"] or row["token_hash"]
    if hmac.compare_digest(current, supplied):
        return row
    if (
        row["previous_proof_hash"]
        and row["previous_until"] is not None
        and now < row["previous_until"]
        and hmac.compare_digest(row["previous_proof_hash"], supplied)
    ):
        return row
    return None


def activate_legacy_member(db: sqlite3.Connection, row: sqlite3.Row, now: int) -> None:
    """Record a real qualifying action without extending an old fixed expiry."""
    if row["created_at"] is not None:
        return
    db.execute(
        "UPDATE sessions SET created_at=?,last_activity_at=?,rotated_at=?,"
        "proof_hash=?,rotation_key=? WHERE token_hash=? AND created_at IS NULL",
        (
            row["expires_at"] - LEGACY_SECONDS,
            now,
            now,
            row["token_hash"],
            secrets.token_hex(32),
            row["token_hash"],
        ),
    )


def renewal_due(db: sqlite3.Connection, raw: str, now: int) -> bool:
    row = lookup(db, raw, now)
    if row is None or row["created_at"] is None:
        return False
    return now >= row["rotated_at"] + ROTATION_SECONDS or not hmac.compare_digest(
        row["proof_hash"], digest(parts(raw)[1])
    )


def _successor(row: sqlite3.Row, proof: str) -> str:
    # The server-private key allows two requests presenting the same prior
    # proof to receive the same successor; no raw bearer is saved in SQLite.
    return hmac.new(
        bytes.fromhex(row["rotation_key"]),
        ("sigma-login-proof-v1:" + proof).encode(),
        hashlib.sha256,
    ).hexdigest()


def renew(db: sqlite3.Connection, raw: str, now: int) -> tuple[str, int] | None:
    """Rotate or recover the same successor under the caller's write transaction."""
    row = lookup(db, raw, now)
    if row is None or row["created_at"] is None:
        return None
    _, proof = parts(raw)
    current = hmac.compare_digest(row["proof_hash"], digest(proof))
    if current and now < row["rotated_at"] + ROTATION_SECONDS:
        return None
    successor = _successor(row, proof)
    next_hash = digest(successor)
    if not current:
        if not hmac.compare_digest(row["proof_hash"], next_hash):
            return None
    else:
        db.execute(
            "UPDATE sessions SET proof_hash=?,previous_proof_hash=?,previous_until=?,"
            "rotated_at=? WHERE token_hash=?",
            (
                next_hash,
                row["proof_hash"],
                min(now + ROTATION_GRACE_SECONDS, row["expires_at"]),
                now,
                row["token_hash"],
            ),
        )
    return successor, row["expires_at"]


def touch_subject(db: sqlite3.Connection, subject: str, now: int) -> None:
    """Qualifying account activity updates only still-valid member sessions."""
    cutoff = now - idle_seconds(db, subject)
    db.execute(
        "UPDATE sessions SET last_activity_at=? WHERE subject=? "
        "AND created_at IS NOT NULL AND expires_at>? "
        "AND last_activity_at>? AND last_activity_at<?",
        (now, subject, now, cutoff, now),
    )


def revoke_admitted(db: sqlite3.Connection, admission: tuple[str, str]) -> None:
    """Revoke the exact selector/subject already verified at request admission."""
    db.execute("DELETE FROM sessions WHERE token_hash=? AND subject=?", admission)


def revoke(db: sqlite3.Connection, raw: str, now: int) -> None:
    row = lookup(db, raw, now)
    if row is not None:
        revoke_admitted(db, (row["token_hash"], row["subject"]))


def is_fresh(db: sqlite3.Connection, raw: str, now: int) -> bool:
    row = lookup(db, raw, now)
    if row is None:
        return False
    # Legacy sessions have a known original fixed expiry, not an invented
    # activity timestamp. Derive only their original sign-in time.
    created = row["created_at"]
    if created is None:
        created = row["expires_at"] - LEGACY_SECONDS
    return 0 <= now - created < ADMIN_FRESH_SECONDS
