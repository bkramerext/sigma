"""Exercise the real browser provider handler in an isolated subprocess."""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class BrowserProviderCompressionTests(unittest.TestCase):
    def test_role_frame_and_strict_non_role_json(self) -> None:
        # The browser fixture intentionally installs process-global fake
        # credentials, HTTP transport and application state. Never import it
        # into the test runner process or share its temporary workspace.
        script = r"""
import asyncio
import json
import tempfile
import httpx
from sigma.context_optimization import pipeline, structural

with tempfile.TemporaryDirectory() as directory:
    tempfile.tempdir = directory
    from browser_checks.provider_fixture import handler

    async def verify():
        context = {
            "cycle": 1,
            "strategy": {"title": "Bounded fixture"},
            "problem": "A bounded mathematical question",
            "prior_artifacts": [
                {"description": "Repeated research evidence. " * 40, "sequence": i}
                for i in range(20)
            ],
            "human_guidance": [{"intervention_id": "fixture-guidance"}],
            "investigator_output": {
                "reasoning_steps": [{"title": "Bounded step"}],
                "assumptions": ["Fixture premise"],
            },
        }
        original = json.dumps(context, ensure_ascii=False)
        encoded = structural.encode(original, len)
        assert len(encoded) < len(original)
        framed = pipeline.HEADER + encoded
        pipeline.verify(original, framed)

        def request(schema, wire):
            return httpx.Request(
                "POST",
                "https://api.openai.com/v1/responses",
                json={
                    "input": wire,
                    "model": "gpt-6.1-sol",
                    "text": {"format": {"name": schema}},
                },
            )

        for role in ("research_investigator", "research_skeptic"):
            plain = await handler(request(role, original))
            encoded_request = request(role, framed)
            saved = encoded_request.content
            compressed = await handler(encoded_request)
            assert plain.status_code == compressed.status_code == 200
            assert plain.json() == compressed.json()
            assert encoded_request.content == saved
            result = json.loads(compressed.json()["output"][0]["content"][0]["text"])
            assert result["human_guidance_reviews"][0]["intervention_id"] == "fixture-guidance"
            if role == "research_skeptic":
                assert result["assumptions_reviewed"] == ["Fixture premise"]
                assert len(result["reasoning_assessments"]) == 1

        for schema in ("sigma_research_qa", "sigma_research_paper"):
            try:
                await handler(request(schema, framed))
            except json.JSONDecodeError:
                pass
            else:
                raise AssertionError("Non-role schema accepted a research codec frame")

    asyncio.run(verify())
"""
        subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            check=True,
            timeout=60,
        )


if __name__ == "__main__":
    unittest.main()
