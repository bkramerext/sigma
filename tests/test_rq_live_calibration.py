"""Focused negative controls for live admission and exclusive receipt custody.

The integrated live runner tests belong to the actual #1054 transport suite.
These tests deliberately never fabricate a valid live context or patch a
positive validator, and never call a real provider.
"""

from __future__ import annotations

import hashlib
import json
import os
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from provider_replay import deny_network
from research_sessions_part1 import setup

from sigma import global_research_settings, project_types
from sigma import research_sessions as sessions
from sigma import rq_bounded_admission as bounded
from sigma import rq_campaign_budget as campaign
from sigma import rq_live_calibration as live
from sigma.projects import ProjectError
from sigma.research_budget import (
    BudgetExceeded,
    new_ledger,
    reserve_before_dispatch,
    settle_after_response,
)
from sigma.rq_architecture_profiles import profiles
from sigma.rq_benchmarks import RUBRIC_VERSION, freeze
from sigma.rq_matched_comparator import scientific_starting_input


class LiveAdmissionNegativeTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_marker_cannot_register_or_execute_outside_verified_context(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "negative.sigma"
            with (
                patch.dict(
                    os.environ,
                    {
                        **profiles()["paired_control"].experiment_environment(),
                        "SIGMA_PROJECTS_ROOT": str(root),
                        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                        "SIGMA_RQ_BOUNDED_ARMS_ENABLED": "1",
                    },
                ),
                patch.object(project_types, "_store_path", return_value=root / "types.json"),
                patch.object(
                    global_research_settings, "_path", return_value=root / "settings.json"
                ),
                deny_network(),
            ):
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
                            ],
                        },
                    },
                )
                view, strategy, _, config = await setup(path)
                sessions.save_limits(
                    str(path),
                    {
                        **sessions.NEW_DEFAULT_LIMITS,
                        "session_duration_minutes": 10,
                        "maximum_estimated_cost_usd": 4.0,
                        "maximum_input_tokens_per_session": 200_000,
                        "output_tokens_per_call": 4000,
                    },
                )
                session_id, key, slot_id = (str(uuid4()) for _ in range(3))
                preview = await sessions.preview_bounded_arm(
                    str(path),
                    strategy.id,
                    key,
                    view.project.id,
                    session_id=session_id,
                    model=config["model"],
                    reasoning_effort=config["reasoning_effort"],
                    deadline_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                    session_settings={"turn_limit": 1, "supervisor_mode": "none"},
                    total_output_token_limit=12_000,
                )
                live._verify_profile("paired_control", preview, None)
                starting = scientific_starting_input(preview)
                case = {
                    "objective": preview["problem"],
                    "rubric": RUBRIC_VERSION,
                    "starting_state_sha256": freeze(starting),
                }
                live._verify_case_input(case, starting)
                for changed_case in (
                    {**case, "objective": "Unmatched objective"},
                    {**case, "rubric": "unregistered-rubric"},
                    {**case, "starting_state_sha256": "0" * 64},
                ):
                    with self.assertRaisesRegex(
                        ValueError, "Case objective, rubric or starting input"
                    ):
                        live._verify_case_input(changed_case, starting)
                with self.assertRaisesRegex(ValueError, "Saved research policy"):
                    live._verify_profile("iteration", preview, None)
                with self.assertRaisesRegex(ValueError, "verification dependency"):
                    live._verify_profile(
                        "paired_control",
                        {**preview, "verification_dependency_version": "changed"},
                        None,
                    )
                contrast_previews = {}
                for arm in ("iteration", "iteration_schedule"):
                    with patch.dict(os.environ, profiles()[arm].experiment_environment()):
                        record = await sessions.preview_bounded_arm(
                            str(path),
                            strategy.id,
                            str(uuid4()),
                            view.project.id,
                            session_id=str(uuid4()),
                            model=config["model"],
                            reasoning_effort=config["reasoning_effort"],
                            deadline_at=preview["deadline_at"],
                            session_settings=preview["session_settings"],
                            total_output_token_limit=12_000,
                        )
                    live._verify_profile(arm, record, None)
                    contrast_previews[arm] = record
                    self.assertEqual(
                        live._matched_controls(record, {"identity_mapping": {}}),
                        live._matched_controls(preview, {"identity_mapping": {}}),
                    )
                    self.assertEqual(record["hard_budget_ledger"], preview["hard_budget_ledger"])
                with self.assertRaisesRegex(ValueError, "Saved research policy"):
                    live._verify_profile("iteration", contrast_previews["iteration_schedule"], None)
                with self.assertRaisesRegex(ValueError, "Saved research policy"):
                    live._verify_profile("iteration_schedule", contrast_previews["iteration"], None)
                changed = deepcopy(contrast_previews["iteration"])
                changed["iteration_policy_config"]["repeat_limit"] = 2
                with self.assertRaisesRegex(ValueError, "Changed adaptive thresholds"):
                    live._verify_profile("iteration", changed, None)
                self.assertNotEqual(
                    live._matched_controls(
                        {**preview, "research_method_version": "changed"}, {"identity_mapping": {}}
                    ),
                    live._matched_controls(preview, {"identity_mapping": {}}),
                )
                marker = bounded.marker_from_preview(
                    preview,
                    slot_id=slot_id,
                    manifest_digest=freeze({"test": "live-negative"}),
                    live_binding_sha256=freeze({"test": "not-authorized"}),
                )
                for field, replacement in (
                    ("model", "unregistered-model"),
                    ("reasoning_effort", "changed-effort"),
                    ("project_id", str(uuid4())),
                    ("idempotency_key", str(uuid4())),
                ):
                    with self.subTest(field=field), self.assertRaises(ProjectError):
                        bounded.validate_record(marker, {**preview, field: replacement}, str(path))
                changed_budget = deepcopy(preview)
                changed_budget["hard_budget_ledger"]["output_tokens_per_call"] += 1
                with self.assertRaisesRegex(ProjectError, "authoritative hard budget"):
                    bounded.validate_record(marker, changed_budget, str(path))
                token_digest = bounded.credential_fingerprint("fixture-only-not-a-real-key")
                self.assertIn("live_history_sha256", marker)
                with self.assertRaisesRegex(ProjectError, "verified operator context"):
                    bounded.register_arm(marker, credential_digest=token_digest)
                with self.assertRaisesRegex(ProjectError, "verified operator context"):
                    bounded.claim_arm(marker)
                with self.assertRaisesRegex(ProjectError, "verified operator context"):
                    bounded.validate_saved_arm(
                        {**preview, bounded.KEY: marker},
                        str(path),
                    )
                self.assertIsNone(bounded.registered_arm(str(path), view.project.id))
                self.assertEqual(sessions._all(str(path)), [])
                # Live-only capture must never run through an ordinary start.
                with self.assertRaisesRegex(ProjectError, "explicit live bounded slot"):
                    await sessions.start_session(
                        str(path),
                        strategy.id,
                        key,
                        view.project.id,
                        "api_key",
                        _bounded_queued_capture=lambda _: self.fail("Unexpected capture"),
                    )
                mock_marker = bounded.marker_from_preview(
                    preview,
                    slot_id=slot_id,
                    manifest_digest=freeze({"test": "mock"}),
                )
                self.assertNotIn("live_binding_sha256", mock_marker)
                bounded.register_arm(mock_marker, credential_digest=token_digest)
                self.assertEqual(
                    bounded.registered_arm(str(path), view.project.id),
                    mock_marker,
                )
                self.assertEqual(sessions._all(str(path)), [])

    async def test_mismatched_authorization_refused_before_slot_directory_or_claim(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "slot"
            target.mkdir(mode=0o700)
            binding = {"arm": "unaided_single_model"}
            validation = {
                "protocol": {},
                "expected_protocol_sha256": "a" * 64,
                "cases": {},
                "snapshots": {},
                "reviewer_seed": 1,
                "preview": {},
                "history_projection": {},
                "expected_history_sha256": "b" * 64,
                "access": {},
                "history_inventory": {},
                "source_bytes": b"",
                "custody_bytes": b"",
                "authorization_bytes": b"changed",
                "expected_authorization_sha256": "c" * 64,
                "consent": {},
                "campaign_plan": {},
                "expected_campaign_sha256": "d" * 64,
                "credential_digest": "e" * 64,
                "campaign_journal": str(root / "campaign-journal.json"),
                "restore_receipt": {},
                "expected_restore_sha256": "f" * 64,
            }
            with deny_network(), self.assertRaisesRegex(ValueError, "authorization artifact"):
                await live.run_unaided_slot(
                    binding,
                    "0" * 64,
                    journal=root / "campaign-journal.json",
                    directory=target,
                    validation=validation,
                )
            self.assertFalse(list(target.iterdir()))
            self.assertFalse((root / "campaign-journal.json").exists())

    def test_comparator_terminal_elapsed_requires_completed_in_deadline_utc_chronology(self):
        result = {
            "dispatch_started_at": "2026-11-30T00:00:00+00:00",
            "response_received_at": "2026-11-30T00:00:02.125000+00:00",
        }
        binding = {"deadline_at": "2026-11-30T00:00:03+00:00"}
        self.assertEqual(
            live._comparator_terminal_elapsed(result, binding, {"status": "completed"}), 2.125
        )
        self.assertEqual(
            live._comparator_terminal_elapsed(
                {**result, "response_received_at": result["dispatch_started_at"]},
                binding,
                {"status": "completed"},
            ),
            0.0,
        )
        for status in ("failed", "incomplete", "unknown", None):
            self.assertIsNone(
                live._comparator_terminal_elapsed(result, binding, {"status": status})
            )
        self.assertIsNone(
            live._comparator_terminal_elapsed(
                {**result, "response_received_at": "2026-11-30T00:00:04+00:00"},
                binding,
                {"status": "completed"},
            )
        )
        for changed in (
            {**result, "response_received_at": "2026-11-29T23:59:59+00:00"},
            {**result, "response_received_at": "2026-11-30T00:00:02"},
            {**result, "response_received_at": "2026-11-30T01:00:02+01:00"},
        ):
            with self.assertRaisesRegex(ValueError, "Invalid comparator dispatch"):
                live._comparator_terminal_elapsed(changed, binding, {"status": "completed"})

    def test_terminal_evidence_rejects_wrong_independent_result_digest(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            live._write_record(root / "result.json", {"version": "not-a-real-terminal-run"})
            with deny_network(), self.assertRaises(ValueError):
                live.bind_terminal_live_result(
                    root,
                    expected_result_sha256="0" * 64,
                    expected_authorization_sha256="1" * 64,
                )
            self.assertEqual([item.name for item in root.iterdir()], ["result.json"])

    def test_review_eligibility_requires_actual_unchanged_terminal_campaign(self):
        with TemporaryDirectory() as directory:
            journal = Path(directory).resolve() / "campaign-journal.json"
            limits = {
                "call_limit": 1,
                "input_token_limit": 20000,
                "output_tokens_per_call": 32,
                "total_output_token_limit": 32,
                "cost_limit_usd": 1.0,
                "input_price_per_million": 1.0,
                "output_price_per_million": 2.0,
            }
            slots = [
                {"slot_id": "one", "kind": "paired", "binding_sha256": "a" * 64, "limits": limits},
                {"slot_id": "two", "kind": "paired", "binding_sha256": "b" * 64, "limits": limits},
            ]
            plan = campaign.freeze_campaign(
                slots,
                total_cost_nanos=2_000_000_000,
                total_calls=2,
                total_input=40000,
                total_output=64,
            )
            digest = plan["sha256"]
            campaign.initialize(journal, plan, digest)
            terminal: list[tuple[tuple[Path, dict, str, str, str, dict], list[dict], dict]] = []
            for slot in slots:
                ledger = new_ledger(**limits, strict_output_cap=True)
                args: tuple[Path, dict, str, str, str, dict] = (
                    journal,
                    plan,
                    digest,
                    slot["slot_id"],
                    slot["binding_sha256"],
                    ledger,
                )
                campaign.claim_slot(*args)
                call_id = "call"
                wire = b"{}"
                row = reserve_before_dispatch(ledger, call_id=call_id, request_body=wire)
                row["purpose"] = "role"
                row["request_body_sha256"] = hashlib.sha256(wire).hexdigest()
                campaign.check_slot_dispatch(*args, call_id=call_id)
                raw = json.dumps(
                    {
                        "id": "receipt-" + slot["slot_id"],
                        "usage": {"input_tokens": 10, "output_tokens": 20},
                    }
                ).encode()
                sha = hashlib.sha256(raw).hexdigest()
                campaign.capture_slot_receipt(
                    journal,
                    plan,
                    digest,
                    slot["slot_id"],
                    slot["binding_sha256"],
                    call_id=call_id,
                    raw=raw,
                    sha256=sha,
                    http_status=200,
                )
                settle_after_response(ledger, call_id=call_id, input_tokens=10, output_tokens=20)
                campaign.observe_slot_ledger(*args)
                evidence = [{"call_id": call_id, "raw": raw, "sha256": sha}]
                accounting = campaign.reconcile_slot(*args, evidence)
                terminal.append((args, evidence, accounting))
            args, receipts, accounting = terminal[0]
            prefix = (args[0], args[1], args[2], args[3], args[4])
            saved = journal.read_bytes()
            self.assertTrue(
                live._terminal_review_eligible(*args, receipts, accounting, completed=True)
            )
            self.assertFalse(
                live._terminal_review_eligible(*args, receipts, accounting, completed=False)
            )
            self.assertFalse(
                live._terminal_review_eligible(
                    *args, receipts, {**accounting, "reported_tokens": None}, completed=True
                )
            )
            blocked = deepcopy(args[-1])
            blocked["blocked_reason"] = "test fence after settlement"
            self.assertFalse(
                live._terminal_review_eligible(
                    *prefix,
                    blocked,
                    receipts,
                    accounting,
                    completed=True,
                )
            )
            altered = deepcopy(args[-1])
            altered["calls"][0]["request_body_sha256"] = "0" * 64
            with self.assertRaises(BudgetExceeded):
                live._terminal_review_eligible(
                    *prefix,
                    altered,
                    receipts,
                    accounting,
                    completed=True,
                )
            with self.assertRaises(BudgetExceeded):
                live._terminal_review_eligible(
                    *args,
                    terminal[1][1],
                    accounting,
                    completed=True,
                )
            self.assertEqual(journal.read_bytes(), saved)

    def test_exact_unaided_wire_refuses_resource_and_access_drift(self):
        starting = {"objective": "Synthetic claim", "strategies": []}
        binding = {
            "starting_state_sha256": freeze(starting),
            "model": "fixture-model",
            "reasoning_effort": "medium",
            "limits": {"output_tokens_per_call": 32},
        }
        wire = live._unaided_wire(binding, starting)
        live._verify_unaided_wire(binding, starting, wire)
        request = json.loads(wire)
        for altered in (
            {**request, "model": "other"},
            {**request, "reasoning": {"effort": "high"}},
            {**request, "max_output_tokens": 33},
            {**request, "input": "{}"},
            {**request, "instructions": "Use external evidence."},
            {**request, "store": True},
            {**request, "tools": [{"type": "web_search"}]},
        ):
            with self.assertRaisesRegex(ValueError, "scientific input, access or resource"):
                live._verify_unaided_wire(binding, starting, live.chat.response_body(altered))
        with self.assertRaisesRegex(ValueError, "logical scientific input changed"):
            live._unaided_wire(binding, {**starting, "objective": "Changed"})

    def test_unmetered_auxiliary_live_profiles_are_refused(self):
        for name in ("combined_auxiliary", "combined_auxiliary_v2", "unregistered"):
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(ValueError, "Unsupported live profile"),
            ):
                live._profile_for(name)

    def test_exact_receipt_custody_and_explicit_identity_map(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "response.bin"
            exact = b'{ "id": "actual", "usage": {"input_tokens":1,"output_tokens":2}}\n'
            live._write_once(path, exact)
            self.assertEqual(path.read_bytes(), exact)
            self.assertFalse(path.stat().st_mode & 0o077)
            with self.assertRaises(FileExistsError):
                live._write_once(path, b"replacement")
            self.assertEqual(path.read_bytes(), exact)
        value = {"session_id": "physical", "statement": "Keep physical intact in prose."}
        logical = live._logical_starting(value, {"identity_mapping": {"original": "physical"}})
        self.assertEqual(logical["session_id"], "original")
        self.assertEqual(logical["statement"], value["statement"])
        with self.assertRaisesRegex(ValueError, "Ambiguous restored identities"):
            live._logical_starting(value, {"identity_mapping": {"a": "physical", "b": "physical"}})


if __name__ == "__main__":
    unittest.main()
