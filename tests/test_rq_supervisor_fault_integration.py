"""Supplemental real registered Supervisor fault integration (offline only)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx
from bounded_arm_supervisor_fault_fixture import assert_supervisor_fault_denied
from provider_replay import deny_network, synthetic_transport
from research_sessions_part1 import setup
from test_research_iteration_contracts import SUPERVISOR_RESPONSE
from test_rq_bounded_arm_integration import BoundedWireFixture

from sigma import chat, chatgpt_auth, global_research_settings, project_types, session_log
from sigma import research_sessions as sessions
from sigma import rq_bounded_admission as admission
from sigma.projects import ProjectError
from sigma.research_budget import reserve_before_dispatch
from sigma.rq_architecture_profiles import profiles
from sigma.rq_benchmarks import freeze


async def assert_changed_supervisor_wire_denied(
    path, identifier, strategy, scenario, credential, config
):
    """Fault only the saved reservation; the real transport/settlement guards must deny."""
    before = sessions._read(path, identifier)
    prior = deepcopy(before["hard_budget_ledger"]["calls"])
    prior_ids = {row["call_id"] for row in prior}
    seen = []
    injected = {}
    respond = chat.respond

    def mutate():
        record = sessions._read(path, identifier)
        own = [
            row for row in record["hard_budget_ledger"]["calls"] if row["call_id"] not in prior_ids
        ]
        assert len(own) == 1
        row = own[0]
        assert row["status"] == "reserved" and row["purpose"] == "supervisor"
        if scenario.endswith("purpose"):
            row["purpose"] = "role"
        else:
            row["request_body_sha256"] = "0" * 64
        injected.update(
            row=deepcopy(row),
            tokens=record["tokens_reserved"],
            cost=record["estimated_cost_reserved_usd"],
        )
        sessions._save(path, record)

    async def before_response(**kwargs):
        if scenario.startswith("pre_"):
            mutate()
        return await respond(**kwargs)

    def transport(request):
        record = sessions._read(path, identifier)
        own = [
            row for row in record["hard_budget_ledger"]["calls"] if row["call_id"] not in prior_ids
        ]
        assert len(own) == 1
        row = own[0]
        assert row["request_body_sha256"] == hashlib.sha256(request.content).hexdigest()
        assert row["request_body_bytes"] == len(request.content)
        assert row["purpose"] == "supervisor"
        assert record["supervisor_reviews"][-1]["attempt_status"] == "dispatched_unknown"
        seen.append(row["call_id"])
        assert scenario.startswith("post_"), "Pre-fence mutation reached HTTP"
        mutate()
        return httpx.Response(
            200,
            json={
                "id": "synthetic-supervisor-receipt",
                "status": "completed",
                "model": config["model"],
                "output_text": SUPERVISOR_RESPONSE,
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        )

    with (
        synthetic_transport(credential, config, transport),
        patch.object(chat, "respond", side_effect=before_response),
    ):
        await sessions._portfolio_supervisor_call(identifier, path, strategy, 1, asyncio.Lock())

    final = sessions._read(path, identifier)
    ledger = final["hard_budget_ledger"]
    assert injected, "Actual fault seam was not reached"
    assert [row for row in ledger["calls"] if row["call_id"] in prior_ids] == prior
    rows = [row for row in ledger["calls"] if row["call_id"] not in prior_ids]
    assert len(rows) == 1
    own = rows[0]
    assert own["purpose"] == injected["row"]["purpose"]
    assert own["request_body_sha256"] == injected["row"]["request_body_sha256"]
    assert own["status"] in {"reserved", "unknown"}
    assert own["cost_bound_usd"] == injected["row"]["cost_bound_usd"]
    assert final["tokens_reserved"] == injected["tokens"]
    assert final["estimated_cost_reserved_usd"] == injected["cost"]
    assert ledger.get("strict_integrity_error") or ledger.get("blocked_reason")
    review = final["supervisor_reviews"][-1]
    assert not review.get("assessment") and not review.get("original_process_proposal")
    assert review["status"] != "completed"
    assert review["settlement_failure_kind"] == "strict_budget_integrity"
    if scenario.startswith("pre_"):
        assert review["failure_stage"] == "dispatch_fence"
        assert review["failure_kind"] == "dispatch_denied"
        assert review["provider_response_observed"] is False
    else:
        assert review["failure_stage"] == "settlement"
        assert review["failure_kind"] == "strict_budget_integrity"
        assert review["provider_response_observed"] is True
    assert seen == ([own["call_id"]] if scenario.startswith("post_") else [])


class SupplementalSupervisorFaultTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_registered_supervisor_faults_with_sibling_hold(self):
        for scenario in (
            "purpose",
            "pre_digest",
            "post_purpose",
            "post_digest",
            "duplicate",
            "unrepresentable",
        ):
            with self.subTest(scenario=scenario), TemporaryDirectory() as directory:
                await self.exercise(Path(directory).resolve(), scenario)

    async def exercise(self, root, scenario):
        profile = profiles()["paired_control"]
        token = "synthetic-supervisor-key"
        path = root / "bounded.sigma"
        with (
            patch.dict(
                os.environ,
                {
                    **profile.experiment_environment(),
                    "SIGMA_PROJECTS_ROOT": str(root),
                    "SIGMA_AUTH_HOME": str(root / "auth"),
                    "OPENAI_API_KEY": token,
                    "SIGMA_RQ_BOUNDED_ARMS_ENABLED": "1",
                    "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                },
            ),
            patch.object(project_types, "_store_path", return_value=root / "types.json"),
            patch.object(global_research_settings, "_path", return_value=root / "settings.json"),
            deny_network(),
        ):
            try:
                common = project_types.common_references()["research_standards_references"]
                mathematical = next(
                    item for item in project_types.builtin_types() if item.id == "mathematical"
                )
                project_types.replace_custom_types(
                    [],
                    reference_preferences_update={
                        "common": {"research_standards_references": [row["url"] for row in common]},
                        mathematical.id: {
                            "research_standards_references": [
                                row["url"] for row in mathematical.research_standards_references
                            ]
                        },
                    },
                )
                view, strategy, _, config = await setup(path)
                credential = {
                    "mode": "api_key",
                    "identity": "api_key",
                    "token": token,
                    "status": "connected",
                }
                await chatgpt_auth.select("api_key")
                sessions.save_limits(
                    str(path),
                    {
                        **sessions.NEW_DEFAULT_LIMITS,
                        "session_duration_minutes": 10,
                        "maximum_estimated_cost_usd": 5.0,
                        "maximum_input_tokens_per_session": 200_000,
                        "output_tokens_per_call": 4000,
                    },
                )
                settings = {"turn_limit": 2, "supervisor_mode": "none"}
                identifier, key, slot = (str(uuid4()) for _ in range(3))
                preview = await sessions.preview_bounded_arm(
                    str(path),
                    strategy.id,
                    key,
                    view.project.id,
                    session_id=identifier,
                    model=config["model"],
                    reasoning_effort=config["reasoning_effort"],
                    deadline_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                    session_settings=settings,
                    total_output_token_limit=24_000,
                )
                marker = admission.marker_from_preview(
                    preview, slot_id=slot, manifest_digest=freeze(preview)
                )
                admission.register_arm(
                    marker, credential_digest=admission.credential_fingerprint(token)
                )

                def read():
                    return sessions._read(str(path), identifier)

                def validate(record):
                    return admission.validate_saved_arm(record, str(path))

                async def defer_worker(*_args, **_kwargs):
                    return None

                wire = BoundedWireFixture(read, validate)
                with (
                    synthetic_transport(credential, config, wire),
                    patch.object(sessions, "_worker", new=defer_worker),
                ):
                    started = await sessions.start_session(
                        str(path),
                        strategy.id,
                        key,
                        view.project.id,
                        "api_key",
                        session_settings=settings,
                        matched_arm_slot=slot,
                    )
                    self.assertEqual(started["id"], identifier)
                    self.assertNotIn(
                        "supervisor_steering_policy_version", started["session_settings"]
                    )
                    await asyncio.sleep(0)
                    record = read()
                    self.assertEqual(validate(record), marker)
                    record["status"] = "running"
                    sessions._save(str(path), record)
                    state_lock = asyncio.Lock()
                    for role in ("investigator", "skeptic"):
                        self.assertTrue(
                            await sessions._portfolio_role_call(
                                identifier,
                                str(path),
                                strategy.id,
                                role,
                                1,
                                asyncio.Semaphore(1),
                                state_lock,
                            )
                        )
                wire.assert_accounted({"investigator", "skeptic"})
                record = read()
                accepted = deepcopy(record["steps"])
                self.assertEqual([step["role"] for step in accepted], ["investigator", "skeptic"])
                # Genuine durable reservation through the authoritative budget API.
                # It models another in-flight branch and is never dispatched.
                sibling_id = str(uuid4())
                body = b"independent synthetic sibling reservation"
                sibling = reserve_before_dispatch(
                    record["hard_budget_ledger"],
                    call_id=sibling_id,
                    request_body=body,
                    output_token_reservation=32,
                    allow_concurrent=True,
                )
                sibling.update(purpose="role", request_body_sha256=hashlib.sha256(body).hexdigest())
                record["calls_used"] += 1
                record["tokens_reserved"] = (
                    int(record.get("tokens_reserved") or 0)
                    + sibling["input_token_bound"]
                    + sibling["output_token_reservation"]
                )
                record["estimated_cost_reserved_usd"] = (
                    float(record.get("estimated_cost_reserved_usd") or 0)
                    + sibling["cost_bound_usd"]
                )
                sessions._save(str(path), record)
                held = deepcopy(sibling)
                if scenario in {"purpose", "duplicate", "unrepresentable"}:
                    await assert_supervisor_fault_denied(
                        str(path), identifier, strategy.id, 1, scenario, credential, config
                    )
                else:
                    await assert_changed_supervisor_wire_denied(
                        str(path), identifier, strategy.id, scenario, credential, config
                    )
                after = read()
                self.assertEqual(after["steps"], accepted)
                self.assertEqual(after[admission.KEY], marker)
                self.assertFalse(after["supervisor_reviews"][-1].get("assessment"))
                self.assertFalse(after["supervisor_reviews"][-1].get("original_process_proposal"))
                self.assertEqual(
                    next(
                        row
                        for row in after["hard_budget_ledger"]["calls"]
                        if row["call_id"] == sibling_id
                    ),
                    held,
                )
                self.assertTrue(
                    after["hard_budget_ledger"].get("strict_integrity_error")
                    or after["hard_budget_ledger"].get("blocked_reason")
                )
                # No repair, replay, or extra dispatch after the fault.
                with (
                    synthetic_transport(
                        credential,
                        config,
                        lambda _: self.fail("Unexpected Resume provider dispatch"),
                    ),
                    self.assertRaises(ProjectError),
                ):
                    await sessions.control_session(str(path), identifier, "resume")
            finally:
                session_log.flush()


if __name__ == "__main__":
    unittest.main()
