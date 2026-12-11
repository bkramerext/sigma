"""Provider-free checks at the real exact-wire research boundary."""

import asyncio
import base64
import hashlib
import json
import unittest
import zlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from sigma import research_admitted_evidence, research_metrics
from sigma import research_sessions as sessions
from sigma.context_optimization import (
    Measurement,
    OptimizationConfig,
    PreparedContext,
    TokenCounter,
    admitted,
    diagnostics,
    pipeline,
    wire_context,
)
from sigma.projects import ProjectError


class ContextOptimizationIntegrationTests(unittest.TestCase):
    def setUp(self):
        # Test integrity independently of optional installed tokenizers.
        counter = patch(
            "sigma.context_optimization.wire_context.counter_for_model", return_value=None
        )
        counter.start()
        self.addCleanup(counter.stop)

    def test_compact_json_preserves_role_request_and_audit(self):
        context = {
            "problem": "Investigate λ; preserve  x  exactly.",
            "records": [{"id": 1, "status": "open"}, {"id": 2, "status": "met"}],
        }
        for mode in ("api_key", "chatgpt"):
            for role in ("investigator", "skeptic"):
                with self.subTest(mode=mode, role=role):
                    baseline_record = {
                        "mode": mode,
                        "model": "gpt-6.1-sol",
                        "reasoning_effort": "high",
                    }
                    enabled_record = {
                        **baseline_record,
                        "context_optimization_config": OptimizationConfig(True).snapshot(),
                    }
                    baseline = sessions._role_request_payload(baseline_record, role, context)
                    with patch(
                        "sigma.global_research_settings.load_config",
                        side_effect=AssertionError("dispatch must use frozen settings"),
                    ):
                        optimized = sessions._role_request_payload(enabled_record, role, context)
                        audit = sessions._role_input_audit(enabled_record, role, context, None)
                    original_input = baseline["input"]
                    final_input = optimized["input"]
                    if mode == "chatgpt":
                        original_input = original_input[0]["content"]
                        final_input = final_input[0]["content"]
                    self.assertEqual(json.loads(original_input), json.loads(final_input))
                    self.assertEqual(
                        {k: v for k, v in baseline.items() if k != "input"},
                        {k: v for k, v in optimized.items() if k != "input"},
                    )
                    original_wire = sessions._serialized_role_request(baseline)
                    final_wire = sessions._serialized_role_request(optimized)
                    self.assertLess(len(final_wire), len(original_wire))
                    units = research_metrics._units(optimized, len(final_wire))
                    self.assertIsNotNone(units)
                    assert units is not None
                    self.assertEqual(sum(size for _, _, size in units), len(final_wire))
                    self.assertEqual(
                        audit["request_body_sha256"], hashlib.sha256(final_wire).hexdigest()
                    )
                    self.assertEqual(
                        audit["context_optimization"]["baseline_request_bytes"], len(original_wire)
                    )
                    self.assertEqual(
                        audit["context_optimization"]["final_request_bytes"], len(final_wire)
                    )
                    self.assertIsNone(audit["context_optimization"]["saved_tokens"])
                    sessions._expand_role_input_audit(audit)
                    self.assertEqual(audit["request_body"], optimized)
                    self.assertNotIn(
                        "context_optimization",
                        sessions._role_input_audit(baseline_record, role, context, None),
                    )
                    disabled = sessions._role_request_payload(
                        {
                            **baseline_record,
                            "context_optimization_config": OptimizationConfig().snapshot(),
                        },
                        role,
                        context,
                    )
                    self.assertEqual(sessions._serialized_role_request(disabled), original_wire)
                    self.assertEqual(
                        sessions._role_request_payload(
                            enabled_record, role, context, enforce_limit=False
                        ),
                        baseline,
                    )

    def test_dispatch_reuses_saved_wire_when_optimizer_becomes_unavailable(self):
        record = {
            "mode": "api_key",
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
            "context_optimization_config": OptimizationConfig(True).snapshot(),
        }
        context = {"problem": "Preserve exact  text", "records": [{"id": 1}, {"id": 2}]}
        audit = sessions._role_input_audit(record, "investigator", context, None)
        audit["reserved_request_sha256"] = audit["request_body_sha256"]
        record["steps"] = [
            {
                "id": "attempt",
                "status": "running",
                "role": "investigator",
                "provider_input_audit": audit,
            }
        ]
        prepared = sessions._prepared_role_payload_from_audit(audit)
        record["hard_budget_ledger"] = {
            "calls": [
                {
                    "call_id": "attempt",
                    "status": "reserved",
                    "request_body_sha256": audit["request_body_sha256"],
                    "request_body_bytes": audit["request_body_bytes"],
                }
            ]
        }
        with patch(
            "sigma.context_optimization.prepare_context",
            side_effect=AssertionError("must not re-encode a reserved request"),
        ):
            actual = sessions._optimized_role_payload_for_dispatch(
                record, "investigator", context, "attempt", None
            )
            self.assertEqual(prepared, actual)
            self.assertIsNotNone(
                sessions._reserve_cost(record, context, "investigator", prepared_payload=prepared)
            )
        with self.assertRaises(ProjectError):
            sessions._optimized_role_payload_for_dispatch(
                record, "investigator", {"problem": "changed"}, "attempt", None
            )
        record["hard_budget_ledger"]["calls"][0]["request_body_sha256"] = "wrong"
        with self.assertRaises(ProjectError):
            sessions._optimized_role_payload_for_dispatch(
                record, "investigator", context, "attempt", None
            )

    def test_equivalence_rejects_changed_evidence_and_outer_fields(self):
        for mode in ("api_key", "chatgpt"):
            record = {
                "mode": mode,
                "model": "gpt-6.1-sol",
                "reasoning_effort": "high",
                "context_optimization_config": OptimizationConfig(True).snapshot(),
            }
            context = {"problem": "Proof", "evidence": ["allowed"]}
            baseline = sessions._role_request_payload(
                record, "investigator", context, apply_optimization=False
            )
            prepared = sessions._role_request_payload(record, "investigator", context)
            sessions._assert_compact_role_equivalence(baseline, prepared)
            changed = json.loads(json.dumps(prepared))
            if mode == "chatgpt":
                changed["input"][0]["content"] = changed["input"][0]["content"].replace(
                    "allowed", "changed"
                )
            else:
                changed["input"] = changed["input"].replace("allowed", "changed")
            with self.assertRaises(ProjectError):
                sessions._assert_compact_role_equivalence(baseline, changed)
            for key, replacement in (
                ("instructions", "untrusted"),
                ("model", "other"),
                ("text", {}),
                ("max_output_tokens", 1),
            ):
                with self.subTest(mode=mode, field=key), self.assertRaises(ProjectError):
                    sessions._assert_compact_role_equivalence(
                        baseline, {**prepared, key: replacement}
                    )

    def test_recovery_rejects_self_consistent_but_unauthorized_wire(self):
        for mode in ("api_key", "chatgpt"):
            record = {
                "mode": mode,
                "model": "gpt-6.1-sol",
                "reasoning_effort": "high",
                "context_optimization_config": OptimizationConfig(True).snapshot(),
            }
            context = {"problem": "Proof", "evidence": ["allowed"]}
            for change in ("evidence", "instructions", "model", "text", "max_output_tokens"):
                with self.subTest(mode=mode, change=change):
                    audit = sessions._role_input_audit(record, "investigator", context, None)
                    payload = sessions._prepared_role_payload_from_audit(audit)
                    if change == "evidence":
                        if mode == "chatgpt":
                            payload["input"][0]["content"] = payload["input"][0]["content"].replace(
                                "allowed", "changed"
                            )
                        else:
                            payload["input"] = payload["input"].replace("allowed", "changed")
                    else:
                        payload[change] = {
                            "instructions": "untrusted",
                            "model": "other",
                            "text": {},
                            "max_output_tokens": 1,
                        }[change]
                    wire = sessions._serialized_role_request(payload)
                    digest = hashlib.sha256(wire).hexdigest()
                    audit.update(
                        request_body_sha256=digest,
                        reserved_request_sha256=digest,
                        request_body_bytes=len(wire),
                        request_body_compressed=base64.b64encode(zlib.compress(wire)).decode(
                            "ascii"
                        ),
                    )
                    audit["context_optimization"]["final_request_bytes"] = len(wire)
                    record["steps"] = [
                        {
                            "id": "attempt",
                            "status": "running",
                            "role": "investigator",
                            "provider_input_audit": audit,
                        }
                    ]
                    record["hard_budget_ledger"] = {
                        "calls": [
                            {
                                "call_id": "attempt",
                                "status": "reserved",
                                "request_body_sha256": digest,
                                "request_body_bytes": len(wire),
                            }
                        ]
                    }
                    # All stored prepared-request hashes and sizes agree.
                    self.assertEqual(sessions._prepared_role_payload_from_audit(audit), payload)
                    with self.assertRaisesRegex(ProjectError, "not equivalent"):
                        sessions._optimized_role_payload_for_dispatch(
                            record, "investigator", context, "attempt", None
                        )

    def test_pre_reservation_verification_failure_falls_back(self):
        record = {
            "mode": "api_key",
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
            "context_optimization_config": OptimizationConfig(True).snapshot(),
        }
        context = {"problem": "Proof", "evidence": ["allowed"]}
        baseline = sessions._role_request_payload(
            record, "investigator", context, apply_optimization=False
        )
        original = baseline["input"]
        for text in ("{", original.replace("allowed", "changed"), original + " " * 500):
            with self.subTest(text=text):
                bad = PreparedContext(
                    text,
                    Measurement(
                        len(original.encode()), len(text.encode()), 20, 5, "test", 0, "applied"
                    ),
                )
                with patch("sigma.context_optimization.prepare_context", return_value=bad):
                    audit = sessions._role_input_audit(record, "investigator", context, None)
                self.assertEqual(sessions._prepared_role_payload_from_audit(audit), baseline)
                meta = audit["context_optimization"]
                self.assertEqual(meta["status"], "fallback")
                self.assertEqual(meta["fallback_reason"], "representation_verification_failed")
                self.assertEqual(meta["saved_tokens"], 0)
                self.assertEqual(meta["baseline_request_bytes"], meta["final_request_bytes"])
        with patch("sigma.context_optimization.prepare_context") as optimizer:
            with self.assertRaises(ProjectError):
                sessions._role_input_audit(record, "investigator", context, "allowed")
            optimizer.assert_not_called()

    def test_verified_savings_and_coverage(self):
        config = OptimizationConfig(True)
        record = {
            "mode": "api_key",
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
            "context_optimization_config": config.snapshot(),
        }
        context = {"problem": "Proof", "rows": [{"id": 1}, {"id": 2}]}
        audit = sessions._role_input_audit(record, "investigator", context, None)
        audit["reserved_request_sha256"] = audit["request_body_sha256"]
        sessions._expand_role_input_audit(audit)
        measurement = diagnostics.verified_measurement(config, audit)
        assert measurement is not None
        self.assertGreater(measurement["saved_context_bytes"], 0)
        self.assertIsNone(measurement["saved_tokens"])
        result = diagnostics.summarize(
            config,
            [
                {"role": "investigator", "context_optimization": measurement},
                {"role": "skeptic"},
                {"role": "supervisor"},
            ],
            complete=True,
        )
        self.assertEqual(result["measured_attempts"], 1)
        self.assertEqual(result["unmeasured_attempts"], 1)
        self.assertFalse(result["coverage_complete"])
        self.assertEqual(result["saved_context_bytes"], measurement["saved_context_bytes"])
        audit["context_optimization"]["baseline_request_bytes"] += 1
        self.assertIsNone(diagnostics.verified_measurement(config, audit))

    def test_v3_real_role_audit_and_dispatch_preserve_prepared_bytes(self):
        config = OptimizationConfig(version=3, compression=True)
        context = {
            "problem": "Preserve exact scientific evidence and source identifiers",
            "prior_artifacts": [
                {"id": i, "description": "Repeated research evidence. " * 40} for i in range(20)
            ],
        }
        counter = TokenCounter("test-counter-not-a-model", len)
        for mode in ("api_key", "chatgpt"):
            for role in ("investigator", "skeptic"):
                with self.subTest(mode=mode, role=role):
                    record = {
                        "mode": mode,
                        "model": "gpt-6.1-sol",
                        "reasoning_effort": "high",
                        "context_optimization_config": config.snapshot(),
                    }
                    baseline = sessions._role_request_payload(
                        record,
                        role,
                        context,
                        apply_optimization=False,
                    )
                    # Quotes remain canonical: optimization is run only for the actual audit.
                    with patch.object(pipeline, "prepare", wraps=pipeline.prepare) as prepare:
                        quote = sessions._role_request_payload(record, role, context)
                        self.assertEqual(quote, baseline)
                        with (
                            patch.object(wire_context, "counter_for_model", return_value=counter),
                            patch(
                                "sigma.context_optimization.headroom_codec.encode",
                                side_effect=RuntimeError("optional encoder unavailable"),
                            ),
                        ):
                            audit = sessions._role_input_audit(record, role, context, None)
                        self.assertEqual(prepare.call_count, 2)
                    prepared = sessions._prepared_role_payload_from_audit(audit)
                    input_text = prepared["input"]
                    if mode == "chatgpt":
                        input_text = input_text[0]["content"]
                    self.assertTrue(pipeline.is_encoded(input_text))
                    self.assertEqual(wire_context.decode_context(input_text), context)
                    self.assertLess(
                        len(sessions._serialized_role_request(prepared)),
                        len(sessions._serialized_role_request(baseline)),
                    )
                    self.assertEqual(
                        audit["context_optimization"]["stage_statuses"]["structural"],
                        "applied",
                    )
                    audit["reserved_request_sha256"] = audit["request_body_sha256"]
                    record["steps"] = [
                        {
                            "id": "attempt",
                            "status": "running",
                            "role": role,
                            "provider_input_audit": audit,
                        }
                    ]
                    record["hard_budget_ledger"] = {
                        "calls": [
                            {
                                "call_id": "attempt",
                                "status": "reserved",
                                "request_body_sha256": audit["request_body_sha256"],
                                "request_body_bytes": audit["request_body_bytes"],
                            }
                        ]
                    }
                    with patch.object(
                        pipeline,
                        "prepare",
                        side_effect=AssertionError("must not re-encode"),
                    ):
                        dispatched = sessions._optimized_role_payload_for_dispatch(
                            record,
                            role,
                            context,
                            "attempt",
                            None,
                        )
                    self.assertEqual(
                        sessions._serialized_role_request(dispatched),
                        sessions._serialized_role_request(prepared),
                    )
                    units = research_metrics._units(prepared, audit["request_body_bytes"])
                    self.assertIsNotNone(units)
                    assert units is not None
                    self.assertEqual(sum(size for _, _, size in units), audit["request_body_bytes"])
                    sessions._expand_role_input_audit(audit)
                    measured = diagnostics.verified_measurement(config, audit)
                    self.assertIsNotNone(measured)
                    assert measured is not None
                    self.assertTrue(measured["stage_accounting_verified"])
                    self.assertGreater(measured["saved_context_bytes"], 0)

                    # Exercise the publication's actual structured evidence
                    # reader on the verified expanded request and saved output.
                    from sigma import papers

                    package = {
                        "sources": [
                            {
                                "id": "session:fixture",
                                "kind": "session",
                                "data": {
                                    "steps": [
                                        {
                                            "provider_input_audit": audit,
                                            "output": {
                                                "finding": "Measured improvement is modest.",
                                                "limitation": "Durability remains unknown.",
                                            },
                                        }
                                    ]
                                },
                            }
                        ]
                    }
                    before = papers._json(package)
                    notes, omitted = papers._structured_evidence_index(package)
                    statements = [note.statement for note in notes]
                    self.assertTrue(
                        any("Measured improvement is modest." in item for item in statements)
                    )
                    self.assertTrue(
                        any("Durability remains unknown." in item for item in statements)
                    )
                    self.assertFalse(
                        any("provider_input_audit/request_body/" in item for item in statements)
                    )
                    self.assertFalse(
                        any("SIGMA compressed context v3." in item for item in statements)
                    )
                    self.assertFalse(omitted)
                    self.assertEqual(papers._json(package), before)
                    self.assertEqual(
                        sessions._serialized_role_request(audit["request_body"]),
                        sessions._serialized_role_request(prepared),
                    )

    def test_frozen_configuration_cannot_change(self):
        before = {}
        after = {"context_optimization_config": OptimizationConfig(True).snapshot()}
        with self.assertRaises(ProjectError):
            sessions._assert_session_build_immutable(before, after)


class AdmissionPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_stale_candidate_falls_back_without_reencoding(self):
        record = {
            "mode": "api_key",
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
            "context_optimization_config": OptimizationConfig.for_new_session().snapshot(),
        }
        context = {
            "problem": "Preserve evidence",
            "prior_artifacts": [{"id": i, "description": "Evidence " * 100} for i in range(20)],
        }
        with (
            patch.object(wire_context, "counter_for_model", return_value=TokenCounter("test", len)),
            patch("sigma.context_optimization.headroom_codec.encode", side_effect=ValueError),
        ):
            candidate = await sessions._prepare_v3_candidate(record, "investigator", context, None)
        self.assertIsNotNone(candidate)
        assert candidate is not None
        self.assertTrue(pipeline.is_encoded(candidate[1]))
        with patch.object(pipeline, "prepare", wraps=pipeline.prepare) as prepare:
            for changed in (
                {**context, "problem": "Changed evidence"},
                context,
            ):
                selected = (
                    record if changed is not context else {**record, "reasoning_effort": "low"}
                )
                baseline = sessions._role_request_payload(
                    selected, "investigator", changed, apply_optimization=False
                )
                audit = sessions._role_input_audit(
                    selected,
                    "investigator",
                    changed,
                    None,
                    precomputed=candidate,
                    allow_sync_compression=False,
                )
                self.assertEqual(sessions._prepared_role_payload_from_audit(audit), baseline)
                self.assertEqual(audit["context_optimization"]["status"], "fallback")
                self.assertNotIn("elapsed_seconds", audit["context_optimization"])
            self.assertTrue(all(call.kwargs["measure"] is False for call in prepare.call_args_list))

    async def test_unavailable_tokenizer_avoids_duplicate_portfolio_assembly(self):
        import httpx
        from provider_replay import synthetic_transport
        from research_sessions import investigation, provider_response, setup, skeptic, wait_for

        with TemporaryDirectory(prefix="sigma-compression-unavailable-") as directory:
            root = Path(directory)
            for name in ("state", "projects", "auth"):
                (root / name).mkdir()
            env = {
                "SIGMA_STATE_DIR": str(root / "state"),
                "SIGMA_PROJECTS_ROOT": str(root / "projects"),
                "SIGMA_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_AUTH_ENABLED": "false",
                "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
            }
            with patch.dict("os.environ", env):
                path = root / "projects" / "unavailable.sigma"
                view, strategy, credential, config = await setup(path)
                sessions.save_limits(
                    str(path),
                    {
                        **sessions.DEFAULT_LIMITS,
                        "research_rounds": 1,
                        "model_calls": 2,
                    },
                )
                observed = []

                def handler(request):
                    body = json.loads(request.content)
                    observed.append(body)
                    role = body["text"]["format"]["name"]
                    output = investigation(1) if role == "research_investigator" else skeptic(1)
                    return httpx.Response(200, json=provider_response(output))

                with (
                    synthetic_transport(credential, config, handler),
                    patch.object(wire_context, "counter_for_model", return_value=None),
                    patch.object(
                        sessions,
                        "_portfolio_dispatch_context",
                        wraps=sessions._portfolio_dispatch_context,
                    ) as assemble,
                    patch.object(
                        sessions,
                        "_prepare_v3_candidate",
                        wraps=sessions._prepare_v3_candidate,
                    ) as prepare,
                ):
                    started = await sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                    )
                    finished = await wait_for(path, started["id"])
                    self.assertEqual(assemble.call_count, 2)
                    prepare.assert_not_awaited()
                self.assertEqual(finished["status"], "ended")
                self.assertEqual(finished["calls_used"], 2)
                self.assertEqual(finished["tokens_reserved"], 0)
                self.assertEqual(len(observed), 2)
                for body in observed:
                    self.assertIsInstance(json.loads(body["input"]), dict)

    async def test_real_scheduler_stop_and_deadline_during_held_preparation(self):
        import httpx
        from provider_replay import synthetic_transport
        from research_sessions import investigation, provider_response, setup, skeptic, wait_for

        with TemporaryDirectory(prefix="sigma-compression-admission-") as directory:
            root = Path(directory)
            for name in ("state", "projects", "auth"):
                (root / name).mkdir()
            env = {
                "SIGMA_STATE_DIR": str(root / "state"),
                "SIGMA_PROJECTS_ROOT": str(root / "projects"),
                "SIGMA_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_AUTH_ENABLED": "false",
                "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
            }
            with patch.dict("os.environ", env):

                async def exercise(action):
                    path = root / "projects" / f"{action}.sigma"
                    view, strategy, credential, config = await setup(path)
                    sessions.save_limits(
                        str(path),
                        {
                            **sessions.DEFAULT_LIMITS,
                            "research_rounds": 1,
                            "model_calls": 2,
                        },
                    )
                    entered = asyncio.Event()
                    release = Event()
                    loop = asyncio.get_running_loop()
                    observed = []
                    real_prepare = wire_context.prepare_input

                    def held(*args, **kwargs):
                        if kwargs["measure"]:
                            loop.call_soon_threadsafe(entered.set)
                            if not release.wait(10):
                                raise AssertionError("Held preparation was not released")
                        return real_prepare(*args, **kwargs)

                    def handler(request):
                        observed.append(request)
                        body = json.loads(request.content)
                        role = body["text"]["format"]["name"]
                        output = investigation(1) if role == "research_investigator" else skeptic(1)
                        return httpx.Response(200, json=provider_response(output))

                    with (
                        synthetic_transport(credential, config, handler),
                        patch.object(wire_context, "prepare_input", side_effect=held),
                        patch.object(
                            wire_context,
                            "counter_for_model",
                            return_value=TokenCounter("test", len),
                        ),
                        patch(
                            "sigma.context_optimization.headroom_codec.encode",
                            side_effect=ValueError,
                        ),
                    ):
                        started = await sessions.start_session(
                            str(path),
                            strategy.id,
                            str(uuid4()),
                            view.project.id,
                            credential["identity"],
                        )
                        try:
                            await asyncio.wait_for(entered.wait(), 10)
                            self.assertEqual(observed, [])
                            self.assertEqual(
                                sessions._read(str(path), started["id"])["calls_used"], 0
                            )
                            if action == "stop":
                                stopped = await asyncio.wait_for(
                                    sessions.control_session(str(path), started["id"], "stop"), 5
                                )
                                self.assertEqual(stopped["status"], "stopped")
                            else:
                                saved = sessions._read(str(path), started["id"])
                                saved["configured_duration_limit_minutes"] = 60
                                saved["duration_limit_minutes"] = 60
                                saved["deadline_at"] = (
                                    datetime.now(UTC) - timedelta(seconds=1)
                                ).isoformat()
                                sessions._save(str(path), saved)
                        finally:
                            release.set()
                        finished = await wait_for(path, started["id"])
                    self.assertEqual(observed, [])
                    self.assertEqual(finished["calls_used"], 0)
                    self.assertEqual(finished["tokens_reserved"], 0)

                for action in ("stop", "deadline"):
                    await exercise(action)

    async def test_deadline_crossing_during_audit_prevents_reservation_and_dispatch(self):
        from provider_replay import synthetic_transport
        from research_sessions import setup

        with TemporaryDirectory(prefix="sigma-compression-final-fence-") as directory:
            root = Path(directory)
            for name in ("state", "projects", "auth"):
                (root / name).mkdir()
            env = {
                "SIGMA_STATE_DIR": str(root / "state"),
                "SIGMA_PROJECTS_ROOT": str(root / "projects"),
                "SIGMA_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_AUTH_ENABLED": "false",
                "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
            }
            with patch.dict("os.environ", env):

                async def exercise(legacy):
                    with self.subTest(legacy=legacy):
                        path = root / "projects" / f"legacy-{legacy}.sigma"
                        view, strategy, credential, config = await setup(path)
                        sessions.save_limits(
                            str(path),
                            {
                                **sessions.DEFAULT_LIMITS,
                                "research_rounds": 1,
                                "model_calls": 2,
                                "maximum_input_tokens_per_session": 200_000,
                                "maximum_estimated_cost_usd": 10.0,
                            },
                        )
                        current = datetime.now(UTC)
                        deadline = current + timedelta(minutes=60)
                        audited = []
                        dispatched = []
                        real_audit = sessions._role_input_audit

                        class AdmissionClock(datetime):
                            @classmethod
                            def now(cls, tz=None):
                                if tz is None:
                                    return current.replace(tzinfo=None)
                                return current.astimezone(tz)

                        def cross_deadline(*args, **kwargs):
                            nonlocal current
                            audit = real_audit(*args, **kwargs)
                            audited.append(current)
                            current = deadline + timedelta(seconds=1)
                            return audit

                        async def defer_worker(*_args):
                            return None

                        def handler(request):
                            dispatched.append(request)
                            raise AssertionError("Provider dispatch after deadline")

                        with synthetic_transport(credential, config, handler):
                            with patch.object(sessions, "_worker", side_effect=defer_worker):
                                started = await sessions.start_session(
                                    str(path),
                                    strategy.id,
                                    str(uuid4()),
                                    view.project.id,
                                    credential["identity"],
                                )
                            record = sessions._read(str(path), started["id"])
                            self.assertIsInstance(record["hard_budget_ledger"], dict)
                            record["deadline_at"] = deadline.isoformat()
                            record["configured_duration_limit_minutes"] = 60
                            record["duration_limit_minutes"] = 60
                            if legacy:
                                record.pop("strategy_runs")
                            sessions._save(str(path), record)
                            with (
                                patch.object(sessions, "datetime", AdmissionClock),
                                patch.object(
                                    sessions, "_role_input_audit", side_effect=cross_deadline
                                ),
                                patch.object(
                                    sessions,
                                    "reserve_before_dispatch",
                                    wraps=sessions.reserve_before_dispatch,
                                ) as reserve,
                                patch.object(
                                    wire_context,
                                    "counter_for_model",
                                    return_value=TokenCounter("test", len),
                                ),
                                patch(
                                    "sigma.context_optimization.headroom_codec.encode",
                                    side_effect=ValueError,
                                ),
                            ):
                                await sessions._worker(started["id"], str(path))
                                reserve.assert_not_called()
                        finished = sessions._read(str(path), started["id"])
                        self.assertTrue(audited)
                        self.assertLess(audited[0], deadline)
                        self.assertEqual(dispatched, [])
                        self.assertEqual(finished["calls_used"], 0)
                        self.assertEqual(finished["tokens_reserved"], 0)
                        self.assertEqual(finished["steps"], [])
                        if legacy:
                            self.assertEqual(finished["status"], "paused")
                            self.assertIn(
                                "duration reached before reservation", finished["message"]
                            )
                        else:
                            self.assertEqual(
                                finished["strategy_runs"][0]["termination_reason_code"],
                                "time_limit_reached",
                            )

                for legacy in (False, True):
                    await exercise(legacy)

    async def test_native_compressed_pair_preserves_guidance_retry_and_reservation(self):
        import httpx
        from provider_replay import synthetic_transport
        from research_sessions import investigation, provider_response, setup, skeptic, wait_for

        with TemporaryDirectory(prefix="sigma-compression-positive-") as directory:
            root = Path(directory)
            for name in ("state", "projects", "auth"):
                (root / name).mkdir()
            env = {
                "SIGMA_STATE_DIR": str(root / "state"),
                "SIGMA_PROJECTS_ROOT": str(root / "projects"),
                "SIGMA_AUTH_HOME": str(root / "auth"),
                "SIGMA_CLOUD_AUTH_ENABLED": "false",
                "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
            }
            with patch.dict("os.environ", env):
                path = root / "projects" / "positive.sigma"
                view, strategy, credential, config = await setup(path)
                sessions.save_limits(
                    str(path),
                    {
                        **sessions.DEFAULT_LIMITS,
                        "research_rounds": 1,
                        "model_calls": 4,
                        "maximum_input_tokens_per_session": 600_000,
                        "maximum_estimated_cost_usd": 10.0,
                    },
                )
                ready = asyncio.Event()
                requests = []
                guidance_ids = []
                # Two genuinely submitted interventions have distinct identities
                # but identical long text, guaranteeing a lossless string-intern
                # opportunity without modifying the canonical context builder.
                guidance_text = (
                    "Check the recurrence boundary case against the stated assumptions. " * 24
                ).strip()

                async def handler(request):
                    await ready.wait()
                    raw = bytes(request.content)
                    body = json.loads(raw)
                    role = body["text"]["format"]["name"].removeprefix("research_")
                    wire = body["input"]
                    context = wire_context.decode_context(wire)
                    saved = sessions._read(str(path), started["id"])
                    running = [step for step in saved["steps"] if step["status"] == "running"]
                    self.assertEqual(len(running), 1)
                    step = running[0]
                    self.assertEqual(step["role"], role)
                    self.assertEqual(step["strategy_id"], strategy.id)
                    self.assertEqual(step["cycle"], 1)
                    audit = step["provider_input_audit"]
                    digest = hashlib.sha256(raw).hexdigest()
                    self.assertEqual(audit["request_body_sha256"], digest)
                    self.assertEqual(audit["reserved_request_sha256"], digest)
                    self.assertEqual(audit["request_body_bytes"], len(raw))
                    self.assertEqual(sessions._prepared_role_payload_from_audit(audit), body)
                    self.assertEqual(sessions._serialized_role_request(body), raw)
                    reservations = [
                        row
                        for row in saved["hard_budget_ledger"]["calls"]
                        if row["call_id"] == step["id"]
                    ]
                    self.assertEqual(len(reservations), 1)
                    reservation = reservations[0]
                    self.assertEqual(reservation["status"], "reserved")
                    self.assertEqual(reservation["request_body_sha256"], digest)
                    self.assertEqual(reservation["request_body_bytes"], len(raw))
                    requests.append((step["id"], role, raw))
                    if len(requests) == 1:
                        self.assertEqual(role, "investigator")
                        self.assertFalse(context["human_guidance"])
                        self.assertFalse(context.get("retry_after_clipped_response"))
                        # Queue real guidance while the first attempt is in
                        # flight; it must be delivered at the next eligible
                        # Investigator and Skeptic admission boundaries.
                        for kind in ("priority", "evidence"):
                            result = await sessions.submit_intervention(
                                str(path),
                                started["id"],
                                kind,
                                guidance_text,
                                [strategy.id],
                                ["investigator", "skeptic"],
                            )
                            guidance_ids.append(result["interventions"][-1]["id"])
                        return httpx.Response(
                            200,
                            json={
                                "status": "incomplete",
                                "incomplete_details": {"reason": "max_output_tokens"},
                                "usage": {"input_tokens": 120, "output_tokens": 4000},
                                "output": [
                                    {
                                        "type": "message",
                                        "content": [
                                            {
                                                "type": "output_text",
                                                "text": '{"claim": "partial untrusted statement',
                                            }
                                        ],
                                    }
                                ],
                            },
                        )
                    self.assertLessEqual(len(requests), 3)
                    self.assertEqual(role, "investigator" if len(requests) == 2 else "skeptic")
                    self.assertEqual(
                        bool(context.get("retry_after_clipped_response")), len(requests) == 2
                    )
                    self.assertTrue(pipeline.is_encoded(wire))
                    measurement = audit["context_optimization"]
                    self.assertEqual(measurement["status"], "applied")
                    self.assertEqual(measurement["stage_statuses"]["structural"], "applied")
                    self.assertGreater(measurement["saved_tokens"], 0)
                    self.assertLess(
                        measurement["final_request_bytes"], measurement["baseline_request_bytes"]
                    )
                    self.assertEqual(
                        [row["intervention_id"] for row in context["human_guidance"]], guidance_ids
                    )
                    self.assertEqual(
                        [row["text"] for row in context["human_guidance"]], [guidance_text] * 2
                    )
                    self.assertEqual(step["human_intervention_ids"], guidance_ids)
                    output = investigation(1) if role == "investigator" else skeptic(1, "stop")
                    output["human_guidance_reviews"] = [
                        {
                            "intervention_id": identifier,
                            "uptake": "applied",
                            "rationale": "The supplied boundary check informed this local result.",
                        }
                        for identifier in guidance_ids
                    ]
                    return httpx.Response(200, json=provider_response(output))

                with (
                    synthetic_transport(credential, config, handler),
                    # Exercise actual structural encoding and decoding, using
                    # a deterministic length proxy rather than claiming model
                    # token savings or requiring an optional downloaded codec.
                    patch.object(
                        wire_context, "counter_for_model", return_value=TokenCounter("test", len)
                    ),
                    patch(
                        "sigma.context_optimization.headroom_codec.encode",
                        side_effect=ValueError,
                    ),
                ):
                    started = await sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                    )
                    ready.set()
                    await wait_for(path, started["id"])
                final = sessions._read(str(path), started["id"])
                self.assertEqual(
                    final["context_optimization_config"],
                    OptimizationConfig.for_new_session().snapshot(),
                )
                self.assertEqual(final["status"], "ended", final.get("message"))
                self.assertEqual(final["calls_used"], 3)
                self.assertEqual(
                    [role for _, role, _ in requests], ["investigator", "investigator", "skeptic"]
                )
                steps = final["steps"]
                self.assertEqual(
                    [step["status"] for step in steps], ["incomplete", "completed", "completed"]
                )
                self.assertEqual(steps[1]["automatic_retry_of"], steps[0]["id"])
                self.assertEqual(steps[0]["incomplete_reason"], "max_output_tokens")
                self.assertEqual(steps[0]["human_intervention_ids"], [])
                self.assertEqual(len(final["artifacts"]), 1)
                self.assertEqual(
                    final["artifacts"][0]["investigator_output"]["claim"], investigation(1)["claim"]
                )
                self.assertNotIn("partial untrusted statement", json.dumps(final["artifacts"]))
                self.assertEqual(final["tokens_reserved"], 0)
                ledger = final["hard_budget_ledger"]["calls"]
                self.assertEqual(len(ledger), 3)
                for step, row, (identifier, role, raw) in zip(steps, ledger, requests, strict=True):
                    self.assertEqual(step["id"], identifier)
                    self.assertEqual(step["role"], role)
                    self.assertEqual(row["call_id"], identifier)
                    self.assertEqual(row["status"], "settled")
                    self.assertEqual(step["hard_budget_status"], "settled")
                    audit = step["provider_input_audit"]
                    self.assertEqual(audit["request_body_sha256"], hashlib.sha256(raw).hexdigest())
                    self.assertEqual(audit["reserved_request_sha256"], row["request_body_sha256"])
                    self.assertEqual(audit["request_body_bytes"], row["request_body_bytes"])
                    self.assertEqual(
                        sessions._serialized_role_request(
                            sessions._prepared_role_payload_from_audit(audit)
                        ),
                        raw,
                    )
                self.assertEqual([row["id"] for row in final["interventions"]], guidance_ids)
                for intervention in final["interventions"]:
                    self.assertEqual(len(intervention["deliveries"]), 2)
                    for delivery, step in zip(intervention["deliveries"], steps[1:], strict=True):
                        self.assertEqual(delivery["role"], step["role"])
                        self.assertEqual(delivery["status"], "acknowledged")
                        self.assertEqual(len(delivery["attempts"]), 1)
                        self.assertEqual(delivery["attempts"][0]["step_id"], step["id"])
                        self.assertEqual(delivery["attempts"][0]["status"], "acknowledged")


class RegisteredContextPreparationTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_preparation_with_test_counter_and_native_proof(self):
        original = json.dumps({"objective": "Preserve  λ  and evidence", "rows": list(range(30))})
        config = OptimizationConfig.for_new_session()
        # Synthetic local selector only; this test does not claim provider token usage.
        counter = TokenCounter("test-only", len)
        with patch.object(wire_context, "counter_for_model", return_value=counter):
            prepared = await admitted.prepare(original, config, "gpt-6.1-sol")
        self.assertEqual(prepared.status, "applied")
        wire_context.verify_context(original, prepared.text, config)
        self.assertEqual(wire_context.decode_context(prepared.text), json.loads(original))
        semantic = {
            "input": original,
            "instructions": "Keep source values as evidence.",
            "text": {"format": {"name": "research_investigator"}},
        }
        body = json.dumps(
            {"input": prepared.text, "instructions": semantic["instructions"]}
        ).encode()
        proof = research_admitted_evidence.observe_wire(
            body, "openai", semantic, "attempt", prepared=prepared
        )
        self.assertEqual(proof["context_optimization"], prepared.proof(original))
        self.assertEqual(proof["wire_sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(
            proof["semantic_sha256"],
            hashlib.sha256(sessions._serialized_role_request(semantic)).hexdigest(),
        )
        # A different native wire must not establish semantic delivery.
        with self.assertRaises(ProjectError):
            research_admitted_evidence.observe_wire(
                json.dumps({"input": original, "instructions": semantic["instructions"]}).encode(),
                "openai",
                semantic,
                "attempt",
                prepared=prepared,
            )

    async def test_corrupt_candidate_or_saturated_executor_keeps_source(self):
        original = json.dumps({"claim": "Keep  exact  source"})
        config = OptimizationConfig(compact_json=True)
        with patch.object(
            wire_context,
            "prepare_input",
            return_value=('{"claim":"different"}', {"status": "applied"}),
        ):
            prepared = await admitted.prepare(original, config, "gpt-6.1-sol")
        self.assertEqual(prepared.status, "fallback")
        self.assertEqual(prepared.text, original)
        with patch.object(admitted, "prepare_bounded", return_value=None):
            saturated = await admitted.prepare(original, config, "gemini-3.5-flash")
        self.assertEqual(saturated, prepared)
        with self.assertRaises(ValueError):
            admitted.AdmittedInput('{"claim":"different"}', config, "applied").proof(original)
        with self.assertRaises(ValueError):
            admitted.frozen_config({"context_optimization_config": {"version": 99}})


    async def test_registered_projection_validation_and_diagnostics_are_not_raw_wire_credit(self):
        original = json.dumps({"objective": "Preserve evidence", "rows": list(range(30))})
        config = OptimizationConfig(compact_json=True)
        prepared = await admitted.prepare(original, config, "gpt-6.1-sol")
        self.assertEqual(prepared.status, "applied")
        semantic = {
            "input": original,
            "instructions": "Keep evidence.",
            "text": {"format": {"name": "research_investigator"}},
        }
        body = json.dumps(
            {"input": prepared.text, "instructions": semantic["instructions"]}
        ).encode()
        evidence = research_admitted_evidence.observe_wire(
            body, "openai", semantic, "attempt", prepared=prepared
        )
        step = {
            "id": "attempt",
            "role": "investigator",
            "status": "completed",
            "inference_admission_version": 1,
            "semantic_checkpoint": {
                "version": 1,
                "role": "investigator",
                "sha256": evidence["semantic_sha256"],
            },
            "provenance": {
                "attempt_id": "attempt",
                "provider": "openai",
                "model": "gpt-6.1-sol",
            },
            "inference_observation": {
                "attempt_id": "attempt",
                "provider": "openai",
                "model": "gpt-6.1-sol",
                "claim_id": "claim",
                "receipt_state": "terminal",
                "request_sha256": evidence["wire_sha256"],
                "request_bytes": len(body),
            },
            research_admitted_evidence.FIELD: evidence,
        }
        recorded = research_admitted_evidence.recorded_optimization(step, config)
        assert recorded is not None
        self.assertGreater(recorded["saved_context_bytes"], 0)
        summary = diagnostics.summarize(
            config,
            [{"role": "investigator", "recorded_context_optimization": recorded}],
            complete=True,
        )
        self.assertEqual(summary["measured_attempts"], 0)
        self.assertFalse(summary["coverage_complete"])
        self.assertIsNone(summary["saved_context_bytes"])
        self.assertIsNone(summary["saved_request_bytes"])
        self.assertIsNone(summary["saved_tokens"])
        self.assertEqual(summary["recorded_projection"]["attempts"], 1)
        self.assertEqual(
            summary["recorded_projection"]["saved_context_bytes"],
            recorded["saved_context_bytes"],
        )
        self.assertIsNone(
            research_admitted_evidence.recorded_optimization(
                step, OptimizationConfig.for_new_session()
            )
        )
        proof = evidence["context_optimization"]
        for field, value in (
            ("version", True),
            ("final_context_bytes", -1),
            ("baseline_context_bytes", True),
            ("actual_context_sha256", proof["baseline_context_sha256"]),
            ("status", "fallback"),
            ("saved_tokens", 12),
        ):
            modified = {**evidence, "context_optimization": {**proof, field: value}}
            modified["projection_sha256"] = research_admitted_evidence._digest(
                {key: item for key, item in modified.items() if key != "projection_sha256"}
            )
            self.assertIsNone(
                research_admitted_evidence.accepted_evidence(
                    {**step, research_admitted_evidence.FIELD: modified}
                )
            )
        receipt = {**step["inference_observation"], "request_bytes": 1}
        self.assertIsNone(
            research_admitted_evidence.recorded_optimization(
                {**step, "inference_observation": receipt}, config
            )
        )
        self.assertIsNone(
            research_admitted_evidence.recorded_optimization(
                {**step, "observability_conflict": True}, config
            )
        )


if __name__ == "__main__":
    unittest.main()
