"""Actual live transport fault probe for the offline integrated runner.

The caller must launch a real independently validated synthetic paired slot
through run_paired_slot with two strategies. No context, claim or authority
is manufactured here. A sibling must already have a durable reservation but
must be held before its final gate; never pretend to recall an in-flight call.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from contextlib import contextmanager
from copy import deepcopy
from typing import Any
from unittest.mock import patch

from sigma import research_sessions as sessions
from sigma import rq_bounded_admission as bounded
from sigma import rq_campaign_budget as campaign
from sigma import rq_live_calibration as live


@contextmanager
def capture_collision_probe(
    read: Callable[[], dict[str, Any]],
    *,
    sibling_call_id: str,
):
    """Inject actual exclusive-file failure before a response is parsed.

    Install around a real transport test; release the first HTTP response
    only after the sibling reservation is observed and its gate is deferred.
    The helper directly tests the actual next dispatch guard while still in
    the original verified runner context. The driver owns task coordination.
    """
    capture = live.capture_live_receipt
    exercised: list[str] = []

    def collision(call_id: str, raw: bytes, status: int) -> None:
        if exercised:
            raise AssertionError("Unexpected second raw response after receipt fence")
        record = read()
        marker = record[bounded.KEY]
        state = live._active(marker)
        ledger = record["hard_budget_ledger"]
        rows = {row["call_id"]: row for row in ledger["calls"]}
        assert call_id != sibling_call_id
        assert rows[call_id]["status"] == "reserved"
        assert rows[sibling_call_id]["status"] == "reserved"
        assert status == 200
        sibling = deepcopy(rows[sibling_call_id])
        original_calls = deepcopy(ledger["calls"])
        mirrors = (record["tokens_reserved"], record["estimated_cost_reserved_usd"])
        binding = state["binding"]
        journal = state["journal"]
        plan = state["plan"]
        plan_sha = state["plan_sha256"]
        with campaign._locked(journal):
            claim = campaign._read(journal, plan_sha, plan)["claims"][binding["slot_id"]]
            assert call_id in claim["dispatched_call_ids"]
            assert sibling_call_id not in claim["dispatched_call_ids"]
        name = hashlib.sha256(call_id.encode()).hexdigest() + ".response"
        target = state["directory"] / name
        # Actual exclusive write is the fault seam, not a patched journal or
        # dispatch validator. Preserve this evidence; never erase to retry.
        live._write_once(target, b"synthetic existing capture")
        try:
            capture(call_id, raw, status)
        except FileExistsError:
            pass
        else:
            raise AssertionError("Existing raw capture was overwritten or accepted")
        assert target.read_bytes() == b"synthetic existing capture"
        assert state["capture_failed"] is True
        assert campaign.campaign_report(journal, plan, plan_sha)["stopped"] is True
        saved = read()
        assert saved["hard_budget_ledger"]["calls"] == original_calls
        assert (saved["tokens_reserved"], saved["estimated_cost_reserved_usd"]) == mirrors
        assert rows[sibling_call_id] == sibling
        try:
            live.gate_live_dispatch(saved, sibling_call_id)
        except bounded.BoundedDispatchDenied:
            pass
        else:
            raise AssertionError("Sibling crossed live gate after failed raw capture")
        with campaign._locked(journal):
            claim = campaign._read(journal, plan_sha, plan)["claims"][binding["slot_id"]]
            assert sibling_call_id not in claim["dispatched_call_ids"]
            assert call_id not in claim["captures"]
        assert read()["hard_budget_ledger"]["calls"] == original_calls
        exercised.append(call_id)
        # Do not swallow the actual capture failure in production's caller.
        raise FileExistsError("Synthetic receipt custody collision")

    with patch.object(live, "capture_live_receipt", side_effect=collision):
        yield exercised
    assert len(exercised) == 1


def assert_no_live_resume(path: str, session_id: str, before: dict[str, Any]) -> None:
    """Check exact retained accounting after the driver invokes actual Resume."""
    after = sessions._read(path, session_id)
    assert after["hard_budget_ledger"]["calls"] == before["hard_budget_ledger"]["calls"]
    assert after.get(bounded.KEY) == before.get(bounded.KEY)
