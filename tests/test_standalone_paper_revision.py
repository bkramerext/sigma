"""Provider-free checks for standalone editorial review projection."""

import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from sigma.projects import ProjectError
from sigma.standalone_paper_revision import RunTrace, _coverage, _output_directory, format_review


class StandaloneRevisionTests(unittest.TestCase):
    def test_review_contains_both_manuscripts_and_receipts(self):
        before = {
            "title": "Archived title",
            "abstract": "The original abstract.",
            "sections": [{"heading": "Evidence", "paragraphs": ["Original paragraph."]}],
            "conclusions": ["Original conclusion."],
        }
        after = deepcopy(before)
        after["sections"][0]["paragraphs"][0] = "Improved paragraph."
        work = {
            "editorial_revision": {
                "status": "accepted",
                "units": {
                    "local-1": {
                        "attempts": [{"status": "complete", "usage": {"input_tokens": 10}}],
                        "result": {"decisions": [{"id": "p1", "outcome": "approve"}]},
                    }
                },
            }
        }
        result = format_review({"status": "revised"}, before, after, work)
        self.assertIn("Original paragraph.", result)
        self.assertIn("Improved paragraph.", result)
        self.assertIn("-Original paragraph.", result)
        self.assertIn("+Improved paragraph.", result)
        self.assertIn('"outcome": "approve"', result)
        self.assertIn('"input_tokens": 10', result)

    def test_trace_records_provider_failure_and_passage_coverage(self):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            trace = RunTrace(directory)
            trace.event(
                "provider_start",
                {
                    "call": 1,
                    "schema": "sigma_editorial_localproseedits",
                    "model": "fixture",
                    "thinking": "high",
                    "deadline_seconds": 90,
                    "payload": {"rows": [{"id": "p2", "heading": "Abstract"}]},
                    "instructions": "Fixture prompt",
                },
            )
            trace.event(
                "provider_raw",
                {
                    "call": 1,
                    "response": {"partial_output_text": "unfinished JSON"},
                },
            )
            trace.event(
                "provider_failed",
                {
                    "call": 1,
                    "elapsed_seconds": 90,
                    "error_type": "TimeoutError",
                },
            )
            self.assertIsNone(trace.pending)
            self.assertIn("TimeoutError", (directory / "run.log").read_text())
            self.assertIn("Fixture prompt", (directory / "provider-trace.jsonl").read_text())
            self.assertIn("unfinished JSON", (directory / "provider-trace.jsonl").read_text())
            self.assertNotIn("unfinished JSON", (directory / "run.log").read_text())
            before = {"title": "Title", "abstract": "Before.", "sections": []}
            after = {**before, "abstract": "After."}
            coverage = _coverage(before, after, trace)
            self.assertEqual(coverage["local_attempted_passages"], 1)
            self.assertEqual(coverage["changed_local_eligible_passages"], 1)

    def test_output_is_exclusive_and_outside_project(self):
        with TemporaryDirectory() as tmp:
            project = Path(tmp) / "source.sigma"
            project.mkdir()
            with self.assertRaises(ProjectError):
                _output_directory(str(project), 1, str(project / "experiment"))
            output = Path(tmp) / "experiment"
            self.assertEqual(_output_directory(str(project), 1, str(output)), output)
            with self.assertRaises(FileExistsError):
                _output_directory(str(project), 1, str(output))
            self.assertEqual(list(project.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
