"""Provider-free structural projection tests."""

import unittest
from unittest.mock import patch

from sigma.projects import ProjectError
from sigma.prose_campaign_nine import (
    ARMS,
    RevisedSection,
    StructuredRevision,
    author_prompt,
    project_revision,
)


class StructuredTests(unittest.TestCase):
    def test_prompt_factorial(self):
        for arm in ARMS:
            prompt = author_prompt(arm)
            self.assertEqual("free-form manuscript generated" in prompt, arm.startswith("staged"))
            self.assertEqual("may reorder the original section" in prompt, arm.endswith("flexible"))
            self.assertNotIn("title as heading", prompt)

    def test_reorder_preserves_attachments_and_remaps_links(self):
        old = {
            "claims": [{"id": "C1"}, {"id": "C2"}],
            "sections": [
                {
                    "heading": "A",
                    "paragraphs": ["Old A"],
                    "claim_ids": ["C1"],
                    "tables": [{"caption": "A table"}],
                    "examples": [],
                },
                {
                    "heading": "B",
                    "paragraphs": ["Old B"],
                    "claim_ids": ["C2"],
                    "tables": [],
                    "examples": [],
                },
            ],
            "diagrams": [{"placement_after_section": "A", "caption": "Diagram"}],
            "maps": [],
            "intent_coverage": [{"section_numbers": [1]}],
        }
        result = StructuredRevision(
            sections=[
                RevisedSection(
                    section_index=2, heading="New B", paragraphs=["New B"], claim_ids=["C2"]
                ),
                RevisedSection(
                    section_index=1, heading="New A", paragraphs=["New A [C2]"], claim_ids=["C1"]
                ),
            ]
        )
        with patch("sigma.prose_campaign_nine.papers.PaperDraft.model_validate") as validate:
            validate.side_effect = lambda candidate: type(
                "Checked", (), {"model_dump": lambda self, **kw: candidate}
            )()
            projected = project_revision(old, result, flexible=True)
        self.assertEqual(projected["sections"][1]["tables"], old["sections"][0]["tables"])
        self.assertEqual(projected["sections"][1]["claim_ids"], ["C1", "C2"])
        self.assertEqual(projected["diagrams"][0]["placement_after_section"], "New A")
        self.assertEqual(projected["intent_coverage"][0]["section_numbers"], [2])
        self.assertEqual(projected["claims"], old["claims"])
        with self.assertRaises(ProjectError):
            project_revision(old, result, flexible=False)
