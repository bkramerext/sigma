"""Offline mixed native/registered allowance headroom coverage."""

import sqlite3

from sigma import cloud_research
from sigma.provider_job_lifecycle import _has_auxiliary_headroom


def test_registered_only_headroom_without_native_schema() -> None:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE calls (
            call_id TEXT, session_id TEXT, workspace_id TEXT, status TEXT,
            token_reservation INTEGER, amount_usd REAL, maximum_liability_usd REAL
        );
        CREATE TABLE provider_attempts_v1 (
            attempt_id TEXT, workspace_id TEXT, job_id TEXT, funding TEXT,
            state TEXT, token_hold INTEGER, input_bound INTEGER, output_bound INTEGER,
            held_units INTEGER, charged_units INTEGER, conflict INTEGER
        );
    """)
    assert _has_auxiliary_headroom(
        db, "workspace", "run", scope="metered", calls=2, tokens=1000, units=10000
    )


def test_native_unknown_hold_consumes_original_headroom() -> None:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE calls (
            call_id TEXT, session_id TEXT, workspace_id TEXT, status TEXT,
            token_reservation INTEGER, amount_usd REAL, maximum_liability_usd REAL
        );
        CREATE TABLE provider_attempts_v1 (
            attempt_id TEXT, workspace_id TEXT, job_id TEXT, funding TEXT,
            state TEXT, token_hold INTEGER, input_bound INTEGER, output_bound INTEGER,
            held_units INTEGER, charged_units INTEGER, conflict INTEGER
        );
        CREATE TABLE native_session_attempts_v1 (
            attempt_id TEXT, workspace_id TEXT, job_id TEXT, state TEXT
        );
    """)
    db.execute(
        "INSERT INTO calls VALUES('n','run','workspace','unknown',500,0.0,0.5)"
    )
    db.execute(
        "INSERT INTO native_session_attempts_v1 VALUES('n','workspace','run','unknown')"
    )
    held = cloud_research._usd_units(0.5)
    assert _has_auxiliary_headroom(
        db, "workspace", "run", scope="metered", calls=2, tokens=500, units=held
    )
    assert not _has_auxiliary_headroom(
        db, "workspace", "run", scope="metered", calls=2, tokens=499, units=held
    )
    assert not _has_auxiliary_headroom(
        db, "workspace", "run", scope="metered", calls=2, tokens=500, units=held - 1
    )


def test_native_auxiliary_headroom_counts_unknown_payer_hold() -> None:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE calls (
            call_id TEXT, session_id TEXT, workspace_id TEXT, status TEXT,
            token_reservation INTEGER, amount_usd REAL, maximum_liability_usd REAL
        );
        CREATE TABLE provider_attempts_v1 (
            attempt_id TEXT, workspace_id TEXT, job_id TEXT, funding TEXT,
            state TEXT, token_hold INTEGER, input_bound INTEGER, output_bound INTEGER,
            held_units INTEGER, charged_units INTEGER, conflict INTEGER
        );
        CREATE TABLE native_session_attempts_v1 (
            attempt_id TEXT, workspace_id TEXT, job_id TEXT, state TEXT
        );
    """)
    db.execute(
        "INSERT INTO calls VALUES('n','run','workspace','unknown',500,0.0,0.0)"
    )
    db.execute(
        "INSERT INTO native_session_attempts_v1 VALUES('n','workspace','run','unknown')"
    )
    assert _has_auxiliary_headroom(
        db, "workspace", "run", scope="metered", calls=2, tokens=500, units=0
    )
    assert not _has_auxiliary_headroom(
        db, "workspace", "run", scope="metered", calls=2, tokens=499, units=0
    )
