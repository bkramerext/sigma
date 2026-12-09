"""Regression tests for campaign decision telemetry and durable-response recovery."""

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, MagicMock, patch

from sigma import model_dispatch, papers
from sigma.paper_editorial_revision import digest
from sigma.projects import ProjectError
from sigma.prose_campaign import AuthoredSection, Campaign, JobTrace
from sigma.prose_campaign_sixteen import PublicationEdits


def test_action_decisions_do_not_invalidate_provider_response():
    with TemporaryDirectory() as tmp:
        trace = JobTrace(Path(tmp), "author")
        trace.event(
            "provider_response",
            {
                "call": 1,
                "elapsed_seconds": 1.0,
                "usage": {},
                "response": {
                    "decisions": [
                        {"id": "a", "action": "retain", "replacement": None},
                        {"id": "b", "action": "replace", "replacement": "Better."},
                        {"id": "c", "action": "remove", "replacement": None},
                    ]
                },
            },
        )
        assert dict(trace.decisions) == {"retain": 1, "replace": 1, "remove": 1}


def test_resume_recovers_validated_response_after_trace_keyerror():
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        prior = root / "prior" / "jobs" / "author"
        prior.mkdir(parents=True)
        output = root / "new"
        output.mkdir()
        config = {"model": "fixture", "reasoning_effort": "high"}
        packet = {"working_units": {"abstract": "Original."}}
        value = {
            "decisions": [
                {
                    "id": "abstract",
                    "action": "replace",
                    "replacement": "Better.",
                    "categories": [],
                    "reason": "fixture",
                }
            ]
        }
        request = {
            "schema": "sigma_editorial_campaign_judge",
            "model": "fixture",
            "thinking": "high",
            "instructions": "fixture",
            "payload": packet,
            "response_schema": papers._paper_response_schema(PublicationEdits),
        }
        (prior / "response.json").write_text(json.dumps(value))
        (prior / "receipt.json").write_text(
            json.dumps(
                {
                    "status": "failed",
                    "error_type": "KeyError",
                    "request_sha256": digest(request),
                    "response_sha256": digest(value),
                    "usage": {"estimated_cost_usd": 0.146408},
                }
            )
        )

        async def run():
            runner = Campaign(output, "fixture", "id", {}, config, 1, root / "prior")
            with patch.object(
                papers,
                "_provider_structured",
                side_effect=AssertionError("Recovery must not dispatch a provider call."),
            ) as provider:
                result = await runner.call("author", "fixture", packet, PublicationEdits)
                provider.assert_not_called()
            assert result is not None
            assert result.model_dump(mode="json") == value
            assert runner.receipts["author"]["status"] == "reused"
            assert runner.receipts["author"]["usage"] == {}

        asyncio.run(run())


class DispatchSafetyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        prior = self.root / "prior"
        prior.mkdir()
        self.config = {"model": "fixture", "reasoning_effort": "high"}
        Campaign(prior, "fixture", "id", {}, self.config, 1, None)
        self.jobs = prior / "jobs"
        self.packet = {"text": "Original."}
        self.value = {"heading": "Fixture", "paragraphs": ["Better."]}
        self.request = {
            "schema": "sigma_editorial_campaign_author",
            "model": "fixture",
            "thinking": "high",
            "instructions": "fixture",
            "payload": self.packet,
            "response_schema": papers._paper_response_schema(AuthoredSection),
        }

    def runner(self, name="new", resume=None):
        output = self.root / name
        output.mkdir()
        return Campaign(output, "fixture", "id", {}, self.config, 1, resume or self.jobs.parent)

    def prior(self, label, status=None, *, mismatch=False, response=False):
        folder = self.jobs / label
        folder.mkdir()
        (folder / "request.json").write_text(json.dumps(self.request))
        if status is not None:
            receipt = {
                "status": status,
                "request_sha256": "wrong" if mismatch else digest(self.request),
                "usage": {"input_tokens": 7},
            }
            if response:
                receipt["response_sha256"] = digest(self.value)
            (folder / "receipt.json").write_text(json.dumps(receipt))
        if response:
            (folder / "response.json").write_text(json.dumps(self.value))
        return folder

    async def test_ambiguous_and_mismatched_jobs_never_dispatch(self):
        started = self.prior("started")
        (started / "provider-trace.jsonl").write_text('{"event":"provider_start"}\n')
        self.prior("failed", "failed")
        self.prior("interrupted", "interrupted")
        self.prior("intent", "dispatch_intent")
        self.prior("wrong", "complete", mismatch=True, response=True)
        self.prior("missing", "complete")
        corrupt = self.prior("corrupt", "complete", response=True)
        (corrupt / "response.json").write_text("{}")
        runner = self.runner()
        with patch.object(papers, "_provider_structured", new_callable=AsyncMock) as provider:
            for label in (
                "started",
                "failed",
                "interrupted",
                "intent",
                "wrong",
                "missing",
                "corrupt",
            ):
                with self.subTest(label=label), self.assertRaisesRegex(ProjectError, "paid retry"):
                    await runner.call(label, "fixture", self.packet, AuthoredSection)
                self.assertEqual(runner.receipts[label]["status"], "blocked")
            provider.assert_not_awaited()

    async def test_chained_resume_inherits_completed_and_unknown_jobs(self):
        self.prior("complete", "complete", response=True)
        self.prior("unknown", "dispatch_intent")
        intermediate = self.runner("intermediate")
        # Interrupt before the intermediate campaign reaches either label.
        runner = self.runner(resume=intermediate.directory)
        with patch.object(papers, "_provider_structured", new_callable=AsyncMock) as provider:
            result = await runner.call("complete", "fixture", self.packet, AuthoredSection)
            with self.assertRaisesRegex(ProjectError, "paid retry"):
                await runner.call("unknown", "fixture", self.packet, AuthoredSection)
            provider.assert_not_awaited()
        self.assertIsNotNone(result)
        self.assertEqual(runner.receipts["complete"]["original_usage"], {"input_tokens": 7})
        self.assertEqual(runner.receipts["unknown"]["status"], "blocked")

    async def test_missing_and_cyclic_ancestors_refuse_dispatch(self):
        intermediate = self.runner("intermediate")
        marker = intermediate.directory / "resume-lineage.json"
        runner = self.runner(resume=intermediate.directory)
        with patch.object(papers, "_provider_structured", new_callable=AsyncMock) as provider:
            for label, parent in (
                ("missing", str(self.root / "missing")),
                ("cycle", str(intermediate.directory)),
            ):
                marker.write_text(json.dumps({"version": 1, "parent": parent}))
                with self.subTest(label=label), self.assertRaisesRegex(ProjectError, "paid retry"):
                    await runner.call(label, "fixture", self.packet, AuthoredSection)
            provider.assert_not_awaited()

    async def test_legacy_missing_job_cannot_authorize_dispatch(self):
        (self.jobs.parent / "resume-lineage.json").unlink()
        runner = self.runner()
        with patch.object(papers, "_provider_structured", new_callable=AsyncMock) as provider:
            with self.assertRaisesRegex(ProjectError, "paid retry"):
                await runner.call("unknown", "fixture", self.packet, AuthoredSection)
            provider.assert_not_awaited()

    async def test_verified_queued_job_and_absent_label_in_complete_chain_can_dispatch(self):
        folder = self.prior("queued")
        (folder / "receipt.json").write_text(
            json.dumps(
                {
                    "status": "queued",
                    "dispatch_protocol": 1,
                    "request_sha256": digest(self.request),
                    "usage": {},
                }
            )
        )
        intermediate = self.runner("intermediate")
        runner = self.runner(resume=intermediate.directory)
        with patch.object(
            papers,
            "_provider_structured",
            return_value=(AuthoredSection.model_validate(self.value), "fixture"),
        ) as provider:
            for label in ("queued", "fresh"):
                result = await runner.call(label, "fixture", self.packet, AuthoredSection)
                self.assertIsNotNone(result)
                self.assertEqual(runner.receipts[label]["status"], "complete")
            self.assertEqual(provider.await_count, 2)

    async def test_complete_reuse_preserves_original_usage(self):
        self.prior("complete", "complete", response=True)
        runner = self.runner()
        with patch.object(papers, "_provider_structured", new_callable=AsyncMock) as provider:
            result = await runner.call("complete", "fixture", self.packet, AuthoredSection)
            provider.assert_not_awaited()
        self.assertIsNotNone(result)
        self.assertEqual(runner.receipts["complete"]["status"], "reused")
        self.assertEqual(runner.receipts["complete"]["original_usage"], {"input_tokens": 7})

    async def test_new_job_persists_intent_before_provider_and_trace_failure_is_nonfatal(self):
        runner = self.runner()

        async def provider(*args, **kwargs):
            receipt = json.loads((runner.directory / "jobs" / "fresh" / "receipt.json").read_text())
            self.assertEqual(receipt["status"], "dispatch_intent")
            self.assertEqual(receipt["request_sha256"], digest(self.request))
            kwargs["on_transport_phase"]("fixture")
            kwargs["on_editorial_raw"]({"status": "completed"})
            kwargs["usage_sink"]["input_tokens"] = 7
            return AuthoredSection.model_validate(self.value), "fixture"

        with (
            patch.object(papers, "_provider_structured", side_effect=provider) as mocked,
            patch.object(JobTrace, "event", side_effect=OSError("fixture disk failure")),
        ):
            result = await runner.call("fresh", "fixture", self.packet, AuthoredSection)
            mocked.assert_awaited_once()
        self.assertIsNotNone(result)
        receipt = runner.receipts["fresh"]
        self.assertEqual(receipt["status"], "complete")
        self.assertEqual(receipt["trace_warning"], "OSError")
        self.assertEqual(receipt["usage"], {"input_tokens": 7})

    async def test_failed_trace_does_not_replace_provider_failure(self):
        runner = self.runner()
        with (
            patch.object(
                papers, "_provider_structured", side_effect=ProjectError("fixture failure")
            ),
            patch.object(JobTrace, "event", side_effect=OSError("fixture disk failure")),
        ):
            result = await runner.call("fresh", "fixture", self.packet, AuthoredSection)
        self.assertIsNone(result)
        receipt = runner.receipts["fresh"]
        self.assertEqual(receipt["error_type"], "ProjectError")
        self.assertEqual(receipt["error_message"], "fixture failure")
        self.assertEqual(receipt["trace_warning"], "OSError")

    async def test_intent_persistence_failure_never_dispatches(self):
        runner = self.runner()
        with (
            patch.object(runner, "_persist_dispatch_intent", side_effect=OSError("disk failure")),
            patch.object(papers, "_provider_structured", new_callable=AsyncMock) as provider,
        ):
            result = await runner.call("fresh", "fixture", self.packet, AuthoredSection)
            provider.assert_not_awaited()
        self.assertIsNone(result)
        self.assertEqual(runner.receipts["fresh"]["status"], "failed")


class TransportDiagnosticTests(unittest.IsolatedAsyncioTestCase):
    async def test_completed_response_settles_and_validates_despite_trace_failure(self):
        binding = {"mode": "chatgpt", "token": "fixture"}
        config = {"model": "fixture", "reasoning_effort": "high"}
        raw = {
            "status": "completed",
            "model": "fixture",
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps({"heading": "Fixture", "paragraphs": ["Better."]}),
                        }
                    ],
                }
            ],
        }
        trace = MagicMock(side_effect=OSError("fixture disk failure"))
        with (
            patch.object(papers, "_paper_connection_at_dispatch", return_value=(binding, config)),
            patch.object(papers.login_activity, "require_execution_access"),
            patch.object(model_dispatch, "uses_personal_worker", return_value=True),
            patch.object(model_dispatch, "private_response_if_selected", return_value=raw),
            patch.object(papers.cloud_research, "settle_provider_attempt") as settle,
            self.assertLogs("sigma.lifecycle", level="WARNING") as warnings,
        ):
            result, model = await papers._provider_structured(
                {},
                binding,
                config,
                instructions="fixture",
                schema_name="sigma_editorial_campaign_author",
                response_model=AuthoredSection,
                on_transport_phase=trace,
                on_editorial_raw=trace,
            )
        settle.assert_called_once_with(None, raw)
        self.assertEqual(model, "fixture")
        self.assertEqual(result.model_dump()["heading"], "Fixture")
        self.assertTrue(any("editorial_diagnostic_failed" in row for row in warnings.output))

    async def test_partial_stream_trace_failure_does_not_mask_original_exception(self):
        binding = {"mode": "chatgpt", "token": "fixture"}
        config = {"model": "fixture", "reasoning_effort": "high"}
        trace = MagicMock(side_effect=OSError("fixture disk failure"))
        client = MagicMock()
        client.__aenter__.return_value = client
        client.stream.return_value.__aenter__.return_value.status_code = 200

        async def incomplete(*args, **kwargs):
            kwargs["on_text_delta"]("partial")
            raise ProjectError("fixture stream failure")

        with (
            patch.object(papers, "_paper_connection_at_dispatch", return_value=(binding, config)),
            patch.object(papers.login_activity, "require_execution_access"),
            patch.object(model_dispatch, "uses_personal_worker", return_value=False),
            patch.object(model_dispatch, "private_response_if_selected", return_value=None),
            patch.object(papers.cloud_workspaces, "enabled", return_value=False),
            patch.object(papers.httpx, "AsyncClient", return_value=client),
            patch.object(papers, "completed", side_effect=incomplete),
            self.assertLogs("sigma.lifecycle", level="WARNING"),
            self.assertRaisesRegex(ProjectError, "fixture stream failure"),
        ):
            await papers._provider_structured(
                {},
                binding,
                config,
                instructions="fixture",
                schema_name="sigma_editorial_campaign_author",
                response_model=AuthoredSection,
                on_transport_phase=trace,
                on_editorial_raw=trace,
            )
        trace.assert_any_call({"partial_output_text": "partial"})
