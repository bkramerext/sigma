"""Real private import and historical restore rejection tests, no provider."""

import json
import os
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx
from provider_replay import deny_network, synthetic_transport
from research_sessions_part1 import investigation, provider_response, setup, skeptic, wait_for
from test_research_iteration_contracts import SUPERVISOR_RESPONSE

from sigma import (
    chat,
    chatgpt_auth,
    global_research_settings,
    project_bundle,
    project_types,
    session_log,
)
from sigma import research_sessions as sessions
from sigma.projects import ProjectError, initialize_project, inspect_project
from sigma.rq_architecture_profiles import profiles
from sigma.rq_benchmarks import freeze
from sigma.rq_historical_input import freeze_history_projection
from sigma.rq_historical_restore import (
    _rebind,
    original_obligation_aliases,
    restore_historical_project,
    verify_historical_restore,
)


class HistoricalRestoreTests(unittest.TestCase):
    def fixture(self, root):
        source = root / "source.sigma"
        view = initialize_project(source, "Historical project", "Preserve the original argument.")
        identifier = str(uuid4())
        record = {
            "id": identifier,
            "project_id": view.project.id,
            "project_path": str(source),
            "idempotency_key": str(uuid4()),
            "session_number": 1,
            "status": "ended",
            "artifacts": [{"id": "finding", "claim_or_question": "Unresolved boundary"}],
            "steps": [{"id": "failed", "status": "failed", "failure_kind": "timeout"}],
            "strategy_runs": [],
        }
        members = project_bundle._decode(json.loads(project_bundle.encode(source)))
        members[f"research-sessions/{identifier}.json"] = json.dumps(record).encode()
        members["evidence/retained.txt"] = b"Original source facts.\n"
        return record, members

    def export(self, members):
        raw = json.dumps(project_bundle.stored_bundle(members)).encode()
        return raw, sha256(raw).hexdigest()

    def test_actual_private_restore_and_complete_record_parity(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(root)}):
                original, members = self.fixture(root)
                raw, digest = self.export(members)
                destination = root / "copy.json"
                receipt = restore_historical_project(raw, digest, destination)
                self.assertFalse(receipt["dispatch_authorized"])
                copied = project_bundle._decode(project_bundle.read_bundle(destination))
                mapped = receipt["identity_mapping"][original["id"]]
                saved = json.loads(copied[f"research-sessions/{mapped}.json"])
                self.assertNotEqual(saved["project_id"], original["project_id"])
                self.assertEqual(saved["artifacts"], original["artifacts"])
                self.assertEqual(saved["steps"], original["steps"])
                self.assertEqual(
                    saved["continuation_history_origin"],
                    {
                        "kind": "rekeyed_copy",
                        "session_id": original["id"],
                        "project_id": original["project_id"],
                        "ancestors": [original["id"]],
                    },
                )
                self.assertEqual(copied["evidence/retained.txt"], members["evidence/retained.txt"])
                verify_historical_restore(destination, receipt, receipt["sha256"], [saved])
                with self.assertRaises(ValueError):
                    verify_historical_restore(destination, receipt, receipt["sha256"], [])
                with self.assertRaises(ValueError):
                    verify_historical_restore(destination, receipt, "0" * 64, [saved])
                other = restore_historical_project(raw, digest, root / "other.json")
                with self.assertRaises(ValueError):
                    verify_historical_restore(destination, other, other["sha256"], [saved])
                altered_lineage = deepcopy(saved)
                altered_lineage["continuation_history_origin"]["project_id"] = str(uuid4())
                with self.assertRaises(ValueError):
                    verify_historical_restore(
                        destination, receipt, receipt["sha256"], [altered_lineage]
                    )
                changed_record = {**saved, "id": str(uuid4())}
                with self.assertRaises(ValueError):
                    verify_historical_restore(
                        destination, receipt, receipt["sha256"], [changed_record]
                    )
                with self.assertRaises(ValueError):
                    restore_historical_project(raw, digest, destination)
                project_bundle.write_file(destination, "evidence/retained.txt", b"Changed")
                with self.assertRaises(ValueError):
                    verify_historical_restore(destination, receipt, receipt["sha256"], [saved])

    def test_reject_changed_export_active_history_and_prose_rewrite_before_publication(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": str(root)}):
                original, members = self.fixture(root)
                raw, digest = self.export(members)
                destination = root / "copy.json"
                with self.assertRaises(ValueError):
                    restore_historical_project(raw, "0" * 64, destination)
                for changes in (
                    {"status": "running"},
                    {"hard_budget_ledger": {"calls": [{"status": "unknown"}]}},
                    {"id": str(uuid4())},
                    {"pending_investigation": {"claim": "Not accepted"}},
                    {"matched_arm_admission": None},
                    {"artifacts": [{"claim_or_question": "Refer to " + original["id"]}]},
                ):
                    changed = deepcopy(members)
                    changed[f"research-sessions/{original['id']}.json"] = json.dumps(
                        {**original, **changes}
                    ).encode()
                    bad, bad_digest = self.export(changed)
                    with self.subTest(changes=changes), self.assertRaises(ValueError):
                        restore_historical_project(bad, bad_digest, destination)
                    self.assertFalse(destination.exists())
                self.assertEqual(sha256(raw).hexdigest(), digest)


class HistoricalPreviewParityTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_two_restored_previews_preserve_original_logical_history(self):
        """Real ordinary paired execution, two private imports, no preview dispatch."""
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with (
                patch.dict(
                    os.environ,
                    {
                        **profiles()["paired_control"].experiment_environment(),
                        "SIGMA_PROJECTS_ROOT": str(root),
                        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                        "SIGMA_RQ_BOUNDED_ARMS_ENABLED": "0",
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
                            ]
                        },
                    },
                )
                path = root / "original.sigma"
                view, strategy, credential, config = await setup(path)
                credential["identity"] = "api_key"
                settings = {"turn_limit": 1, "supervisor_mode": "none"}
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
                # A real completed response with invalid research output retains
                # its actual usage. Unlike a transport timeout, this can be
                # restored without erasing an unresolved provider liability.
                failed_responses = []

                def invalid_response(_request):
                    failed_responses.append(1)
                    return httpx.Response(200, json=provider_response({"invalid": "fixture"}))

                with synthetic_transport(credential, config, invalid_response):
                    failed_start = await sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        session_settings=settings,
                    )
                    await wait_for(path, failed_start["id"])
                    session_log.flush()
                failed = sessions._read(str(path), failed_start["id"])
                self.assertTrue(failed_responses)
                self.assertEqual(failed["status"], "failed")
                self.assertTrue(any(step["status"] == "failed" for step in failed["steps"]))
                self.assertTrue(
                    all(
                        row["status"] in {"settled", "rejected"}
                        for row in (failed.get("hard_budget_ledger") or {}).get("calls", [])
                    ),
                    "Fixture must not disguise an unresolved provider liability",
                )
                failed_attempt = next(
                    step["id"] for step in failed["steps"] if step["status"] == "failed"
                )
                response = investigation(1)
                response["prior_session_failure_attempt_ids"] = [failed_attempt]
                seen = []

                def handler(request):
                    payload = json.loads(request.content)
                    name = (payload.get("text") or {}).get("format", {}).get("name")
                    seen.append(name)
                    if name is None:
                        result = json.loads(SUPERVISOR_RESPONSE)
                    elif name == "research_investigator":
                        result = response
                    elif name == "research_skeptic":
                        result = skeptic(1)
                    else:
                        raise AssertionError(f"Unexpected historical route: {name}")
                    raw = provider_response(result)
                    raw.update({"id": f"historical-fixture-{uuid4()}", "model": config["model"]})
                    for item in raw["output"]:
                        if item.get("type") == "message":
                            item["role"] = "assistant"
                    return httpx.Response(200, json=raw)

                # Ordinary Supervisor uses chat's separate auth and discovery.
                # Exercise actual isolated API-key selection and HTTP transport.
                with (
                    TemporaryDirectory() as auth_home,
                    patch.dict(
                        os.environ,
                        {"OPENAI_API_KEY": credential["token"], "SIGMA_AUTH_HOME": auth_home},
                    ),
                    patch.object(
                        chat,
                        "models",
                        return_value={
                            "connection": {"status": "connected"},
                            "models": [{"id": config["model"], "availability": "available"}],
                        },
                    ),
                    synthetic_transport(credential, config, handler),
                ):
                    await chatgpt_auth.select("api_key")
                    started = await sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        session_settings=settings,
                    )
                    await wait_for(path, started["id"])
                    session_log.flush()
                original = sessions._read(str(path), started["id"])
                self.assertEqual(original["status"], "ended")
                self.assertEqual(len(original["artifacts"]), 1)
                self.assertEqual(seen, ["research_investigator", "research_skeptic", None])
                self.assertEqual(
                    [row["status"] for row in original["hard_budget_ledger"]["calls"]],
                    ["settled", "settled", "settled"],
                    (seen, original.get("supervisor_reviews")),
                )
                # Independent source-side indexes, not either derived clone.
                prior_id = str(uuid4())
                obligations = sessions._prior_session_obligations_index(
                    str(path), prior_id, [strategy.id]
                )
                findings = sessions._prior_session_findings_index(
                    str(path),
                    prior_id,
                    strategy_ids=[strategy.id],
                    obligation_source_ids={
                        artifact_id
                        for row in obligations[0]
                        for artifact_id in row.get("source_artifact_ids", [])
                    },
                )
                failures = sessions._prior_session_failures_index(str(path), prior_id)
                self.assertTrue(findings[0])
                self.assertTrue(obligations[0])
                self.assertEqual((findings[1], obligations[1], failures[1]), (0, 0, 0))
                self.assertTrue(failures[0])
                self.assertIn(failed_attempt, {row["attempt_id"] for row in failures[0]})
                source_records, unavailable = sessions.read_session_snapshot(str(path))
                self.assertEqual(unavailable, 0)
                followup = sessions._saved_followup_questions(
                    source_records, [strategy.id], findings[0]
                ).get(strategy.id)
                self.assertIsNotNone(followup)
                raw = project_bundle.encode(path)
                digest = sha256(raw).hexdigest()
                access = {
                    "mode": "bounded_live",
                    "source_sha256": sha256(b"original no external source").hexdigest(),
                    "external_acquisition": False,
                    "external_tools": False,
                    "external_synthesis": False,
                }
                logical_inputs = []
                receipts = []
                for index in range(2):
                    target = root / f"restore-{index}.json"
                    receipt = restore_historical_project(raw, digest, target)
                    receipts.append(receipt)
                    restored = inspect_project(target)
                    with (
                        patch.object(sessions, "_worker", side_effect=AssertionError("dispatch")),
                        patch.object(
                            sessions, "configuration", side_effect=AssertionError("discovery")
                        ),
                        patch.object(sessions, "auth_context", side_effect=AssertionError("auth")),
                    ):
                        queued = await sessions.preview_bounded_arm(
                            str(target),
                            strategy.id,
                            str(uuid4()),
                            restored.project.id,
                            session_id=str(uuid4()),
                            model=config["model"],
                            reasoning_effort=config["reasoning_effort"],
                            deadline_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                            session_settings=settings,
                            total_output_token_limit=8000,
                            historical_restore_receipt=receipt,
                            expected_restore_sha256=receipt["sha256"],
                        )
                    mapping = receipt["identity_mapping"]
                    generated = receipt["generated_obligation_aliases"]
                    self.assertTrue(generated)
                    original_aliases = {
                        alias for row in obligations[0] for alias in row.get("alias_ids", [])
                    }
                    self.assertFalse(original_aliases.intersection(generated))
                    physical = project_bundle._decode(project_bundle.read_bundle(target))
                    identity = json.loads(physical["research-sessions/obligation-ids.json"])
                    for alias, entry in generated.items():
                        self.assertIn(alias, identity["digest_aliases"])
                        self.assertIn(entry["original_digest"], original_aliases)
                        row = next(
                            row
                            for row in queued["prior_session_obligations"]
                            if row["obligation_id"] == entry["obligation_id"]
                        )
                        self.assertNotIn(alias, row["alias_ids"])
                        probe = {**row, "alias_ids": [*row["alias_ids"], alias]}
                        self.assertEqual(
                            original_obligation_aliases(probe, receipt), row["alias_ids"]
                        )
                        foreign = "f" * 64
                        probe["alias_ids"].append(foreign)
                        self.assertEqual(
                            original_obligation_aliases(probe, receipt),
                            [*row["alias_ids"], foreign],
                        )
                        with self.assertRaises(ValueError):
                            original_obligation_aliases(
                                {**probe, "obligation_id": "o999999"}, receipt
                            )
                        with self.assertRaises(ValueError):
                            original_obligation_aliases({**probe, "alias_ids": [alias]}, receipt)
                    expected = {
                        "prior_session_findings": _rebind(findings[0], mapping),
                        "prior_session_obligations": _rebind(obligations[0], mapping),
                        "prior_session_failures": _rebind(failures[0], mapping),
                        "approved_continuations": None,
                        "initial_question_provenance": {
                            "primary": _rebind(followup, mapping),
                            "strategies": [
                                {
                                    "strategy_id": row["strategy_id"],
                                    "source": _rebind(followup, mapping),
                                }
                                for row in queued["strategy_runs"]
                            ],
                        },
                    }
                    projection = freeze_history_projection(
                        queued,
                        access=access,
                        expected_source_sha256=access["source_sha256"],
                        history_inventory=expected,
                    )
                    logical = _rebind(
                        projection["starting_input"], {v: k for k, v in mapping.items()}
                    )
                    self.assertEqual(logical["prior_findings"], findings[0])
                    self.assertEqual(logical["prior_obligations"], obligations[0])
                    self.assertEqual(logical["prior_failures"], failures[0])
                    self.assertEqual(logical["objective"], original["problem"])
                    self.assertEqual(logical["initial_question_provenance"]["primary"], followup)
                    self.assertEqual(projection["access"], access)
                    self.assertEqual(receipt["bundle_sha256"], digest)
                    self.assertEqual(
                        projection["starting_input"]["research_method_sources"]["sources"], []
                    )
                    self.assertEqual(queued["hard_budget_ledger"]["calls"], [])
                    records, unavailable = sessions.read_session_snapshot(str(target))
                    self.assertEqual(unavailable, 0)
                    verify_historical_restore(target, receipt, receipt["sha256"], records)
                    tampered = deepcopy(receipt)
                    tampered["generated_obligation_aliases"] = {}
                    tampered["sha256"] = freeze(
                        {key: value for key, value in tampered.items() if key != "sha256"}
                    )
                    with self.assertRaises(ValueError):
                        verify_historical_restore(target, tampered, receipt["sha256"], records)
                    logical_inputs.append(logical)
                self.assertNotEqual(receipts[0]["project_id"], receipts[1]["project_id"])
                self.assertEqual(freeze(logical_inputs[0]), freeze(logical_inputs[1]))
                self.assertEqual(sha256(raw).hexdigest(), digest)
                self.assertEqual(project_bundle.encode(path), raw)

                # Actual preview boundary denies a swapped receipt before any
                # worker, auth, or network action. Then corrupt a retained
                # member between preflight and the locked second observation.
                target = root / "restore-1.json"
                receipt = receipts[1]
                args = {
                    "session_id": str(uuid4()),
                    "model": config["model"],
                    "reasoning_effort": config["reasoning_effort"],
                    "deadline_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                    "session_settings": settings,
                    "total_output_token_limit": 8000,
                }
                restored = inspect_project(target)
                with (
                    patch.object(sessions, "_worker", side_effect=AssertionError("dispatch")),
                    patch.object(sessions, "auth_context", side_effect=AssertionError("auth")),
                    patch.object(
                        sessions, "configuration", side_effect=AssertionError("discovery")
                    ),
                ):
                    for bad_receipt, bad_sha in (
                        (receipts[0], receipts[0]["sha256"]),
                        (receipt, "0" * 64),
                    ):
                        with self.assertRaises((ValueError, ProjectError)):
                            await sessions.preview_bounded_arm(
                                str(target),
                                strategy.id,
                                str(uuid4()),
                                restored.project.id,
                                historical_restore_receipt=bad_receipt,
                                expected_restore_sha256=bad_sha,
                                **args,
                            )
                    original_select = sessions.select_method_sources

                    def change_between_reads(*positional, **keywords):
                        result = original_select(*positional, **keywords)
                        project_bundle.write_file(
                            target, "evidence/race.txt", b"Unexpected added source"
                        )
                        return result

                    with (
                        patch.object(
                            sessions, "select_method_sources", side_effect=change_between_reads
                        ),
                        self.assertRaises((ValueError, ProjectError)),
                    ):
                        await sessions.preview_bounded_arm(
                            str(target),
                            strategy.id,
                            str(uuid4()),
                            restored.project.id,
                            historical_restore_receipt=receipt,
                            expected_restore_sha256=receipt["sha256"],
                            **args,
                        )
                rows, unavailable = sessions.read_session_snapshot(str(target))
                self.assertEqual(unavailable, 0)
                self.assertEqual(len(rows), 2)
                self.assertEqual(project_bundle.encode(path), raw)


if __name__ == "__main__":
    unittest.main()
