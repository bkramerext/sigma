"""Negative saved-state race controls for an actually claimed bounded arm.

The caller supplies the real newly admitted queued record before its worker
starts (defer only task scheduling, never patch registry admission). The
tampered read is a negative test input, not a manufactured positive claim.
The original durable record and registry remain unchanged.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from sigma import research_sessions as sessions
from sigma import rq_bounded_admission as admission
from sigma.projects import ProjectError
from sigma.rq_benchmarks import freeze


def _tampered(record: dict[str, Any], variant: str) -> dict[str, Any]:
    result = deepcopy(record)
    if variant == "stripped":
        del result[admission.KEY]
    elif variant == "rehashed_foreign_slot":
        marker = result[admission.KEY]
        marker["slot_id"] = str(uuid4())
        marker["admission_digest"] = freeze(
            {key: value for key, value in marker.items() if key != "admission_digest"}
        )
        # The cap and every other scientific control remain identical. The
        # actual private registry, not a digest or cap, must deny the slot.
    else:
        raise AssertionError("Unknown negative fixture variant")
    return result


async def assert_registered_guard_reread_denials(path: str, session_id: str) -> None:
    """Exercise real compiler and role preparation reads using the actual validator.

    Run inside the offline synthetic transport and the existing external probe,
    on a fresh claimed queued slot before dispatch. No registry or authority
    function is patched. The negative read seams simulate a concurrent stale
    or corrupt observation; ORANGE separately tests durable relocation/rekey.
    """
    original_read = sessions._read
    initial = original_read(path, session_id)
    marker = admission.validate_saved_arm(initial, path)
    assert initial["status"] == "queued"
    assert initial["calls_used"] == 0
    assert initial["steps"] == []
    assert initial["hard_budget_ledger"]["calls"] == []
    strategy = marker["strategy_ids"][0]

    for variant in ("stripped", "rehashed_foreign_slot"):
        corrupted = _tampered(initial, variant)
        # Check the real registry independently; don't make a mock decide
        # whether the corrupted record is an admitted execution.
        try:
            admission.validate_execution_record(corrupted, path)
        except ProjectError:
            pass
        else:
            raise AssertionError("Actual registry accepted corrupt fixture: " + variant)

        # This helper is the production path immediately after global worker
        # admission. It must independently validate the record under its lock
        # before either external compiler can run.
        with (
            patch.object(sessions, "_read", return_value=deepcopy(corrupted)) as reread,
            patch.object(sessions, "_ensure_supplied_evidence_compilation") as supplied,
            patch.object(sessions, "_ensure_reference_compilation") as reference,
            patch.object(sessions, "_ensure_mandatory_dispatch_preflight") as preflight,
        ):
            try:
                route = await sessions._prepare_worker_external_work(session_id, path)
            except ProjectError:
                pass
            else:
                assert route == "blocked", (variant, route)
            reread.assert_called_once_with(path, session_id)
            supplied.assert_not_called()
            reference.assert_not_called()
            preflight.assert_not_called()
        assert original_read(path, session_id) == initial

        # A valid earlier role/worker read does not authorize a later runtime
        # read. Introduce a proposed computation only in the corrupt snapshot;
        # this is a negative input, not accepted or persisted research.
        runtime_snapshot = deepcopy(corrupted)
        branch = next(
            item for item in runtime_snapshot["strategy_runs"] if item["strategy_id"] == strategy
        )
        branch["pending_investigation"] = {"python_code": "print(1)"}
        with (
            patch.object(sessions, "_read", return_value=deepcopy(runtime_snapshot)),
            patch.object(sessions, "_save") as save,
            patch.object(sessions, "_execute_pending_python") as dispatch,
        ):
            try:
                await sessions._complete_pending_python(
                    session_id, path, strategy, 1, sessions._session_state_lock(session_id)
                )
            except ProjectError:
                pass
            else:
                raise AssertionError("Corrupt bounded runtime preparation was accepted")
            dispatch.assert_not_called()
            save.assert_not_called()
        with (
            patch.object(sessions, "_read", return_value=deepcopy(runtime_snapshot)),
            patch.object(sessions, "_save") as save,
            patch.object(sessions, "find_session_execution") as lookup,
            patch.object(sessions, "execute_research_code") as execute,
        ):
            try:
                await sessions._execute_pending_python(
                    session_id, path, strategy, 1, sessions._session_state_lock(session_id)
                )
            except ProjectError:
                pass
            else:
                raise AssertionError("Corrupt bounded runtime dispatch was accepted")
            lookup.assert_not_called()
            execute.assert_not_called()
            save.assert_not_called()
        assert original_read(path, session_id) == initial

        # One initial valid read followed by a corrupt preparation read;
        # alternatively, two valid reads followed by the optimistic preflight
        # read. Both must deny before optional retrieval, auth or probing.
        for boundary in (2, 3):
            reads = 0

            def read_snapshot(
                actual_path: str,
                actual_id: str,
                *,
                corrupted: dict[str, Any] = corrupted,
                boundary: int = boundary,
            ) -> dict[str, Any]:
                nonlocal reads
                assert (actual_path, actual_id) == (path, session_id)
                reads += 1
                return deepcopy(corrupted if reads == boundary else initial)

            with (
                patch.object(sessions, "_read", side_effect=read_snapshot),
                patch.object(sessions, "_service_optional_role_evidence") as optional,
                patch.object(sessions, "_bounded_arm_credential") as bounded_credential,
                patch.object(sessions, "auth_context") as ordinary_credential,
                patch.object(sessions, "execution_capabilities") as probe,
                patch.object(sessions, "_call_provider") as provider,
            ):
                try:
                    await sessions._portfolio_role_call(
                        session_id,
                        path,
                        strategy,
                        "investigator",
                        1,
                        asyncio.Semaphore(1),
                        sessions._session_state_lock(session_id),
                    )
                except ProjectError:
                    pass
                else:
                    raise AssertionError("Corrupt bounded role read was accepted")
                assert reads == boundary, (variant, boundary, reads)
                optional.assert_not_called()
                bounded_credential.assert_not_called()
                ordinary_credential.assert_not_called()
                probe.assert_not_called()
                provider.assert_not_called()
            assert original_read(path, session_id) == initial

    assert admission.validate_saved_arm(original_read(path, session_id), path) == marker
