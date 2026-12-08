"""Provider-free checks for standalone editorial review projection."""

import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from sigma.projects import ProjectError
from sigma.standalone_paper_revision import _output_directory, format_review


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
