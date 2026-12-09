"""Regression tests for campaign decision telemetry and durable-response recovery."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sigma import papers
from sigma.paper_editorial_revision import digest
from sigma.prose_campaign import Campaign, JobTrace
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
