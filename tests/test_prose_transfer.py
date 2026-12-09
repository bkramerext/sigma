"""Provider-free projection checks for frozen transfer v1."""

import unittest
from copy import deepcopy

from sigma.projects import ProjectError
from sigma.prose_transfer import Revision, editable, project


def fixture():
    return {
        "title": "A test publication",
        "abstract": "Original summary.",
        "problem_framing": ["Context."],
        "methods": ["Method."],
        "limitations": ["Limit."],
        "conclusions": ["Conclusion."],
        "sections": [
            {
                "heading": "Section",
                "paragraphs": ["First.", "Second."],
                "claim_ids": ["C1"],
                "tables": [{"caption": "Table"}],
                "examples": [],
            }
        ],
        "claims": [{"id": "C1"}],
        "diagrams": [{"placement_after_section": "Section"}],
        "publication_layout": None,
    }


class BenchmarkTests(unittest.TestCase):
    def test_revision_preserves_claims_and_attachments(self):
        source = fixture()
        before = deepcopy(source)
        value = editable(source)
        value["sections"] = [
            {
                "section_index": 1,
                "heading": "Result",
                "paragraphs": ["Consolidated."],
            }
        ]
        candidate = project(source, Revision.model_validate(value))
        assert source == before
        assert candidate["claims"] == source["claims"]
        assert candidate["sections"][0]["tables"] == source["sections"][0]["tables"]
        assert candidate["sections"][0]["claim_ids"] == ["C1"]
        assert candidate["diagrams"][0]["placement_after_section"] == "Result"

    def test_revision_rejects_deleting_field_or_anchor(self):
        source = fixture()
        value = editable(source)
        value["limitations"] = []
        with self.assertRaisesRegex(ProjectError, "presence"):
            project(source, Revision.model_validate(value))
        source["sections"][0]["examples"] = [{"after_paragraph": 2}]
        value = editable(source)
        value["sections"] = [
            {
                "section_index": 1,
                "heading": "Section",
                "paragraphs": ["Consolidated."],
            }
        ]
        with self.assertRaisesRegex(ProjectError, "anchored"):
            project(source, Revision.model_validate(value))
