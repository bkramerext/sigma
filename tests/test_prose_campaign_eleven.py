"""Provider-free tests of bounded paragraph editing."""

import unittest

from sigma.projects import ProjectError
from sigma.prose_campaign_ten import ParagraphEdit, ParagraphEdits, apply_paragraph_edits


class TargetedRefinementTests(unittest.TestCase):
    def setUp(self):
        self.original = {
            "claims": [{"id": "C1"}],
            "sections": [
                {
                    "heading": "A heading",
                    "paragraphs": ["One useful long paragraph.", "Unchanged paragraph."],
                    "tables": [{"caption": "Protected"}],
                }
            ],
        }

    def edit(self, replacement="One useful paragraph.", section=1, paragraph=1):
        return ParagraphEdit(
            section_index=section,
            paragraph_index=paragraph,
            replacement=replacement,
            reason="Clearer.",
        )

    def test_preserves_unchanged_content_and_input(self):
        candidate = apply_paragraph_edits(self.original, ParagraphEdits(edits=[self.edit()]))
        self.assertEqual(
            candidate["sections"][0]["paragraphs"],
            ["One useful paragraph.", "Unchanged paragraph."],
        )
        self.assertEqual(candidate["claims"], self.original["claims"])
        self.assertEqual(candidate["sections"][0]["tables"], self.original["sections"][0]["tables"])
        self.assertEqual(
            self.original["sections"][0]["paragraphs"][0], "One useful long paragraph."
        )

    def test_rejects_duplicates_invalid_indices_and_growth(self):
        for edits in (
            [self.edit(), self.edit()],
            [self.edit(section=0)],
            [self.edit(paragraph=3)],
            [self.edit(replacement="word " * 100)],
        ):
            with self.subTest(edits=edits), self.assertRaises(ProjectError):
                apply_paragraph_edits(self.original, ParagraphEdits(edits=edits))
