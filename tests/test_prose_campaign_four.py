"""Provider-free checks of layered publication rendering."""

import unittest

from sigma.projects import ProjectError
from sigma.prose_campaign_four import ARMS, Detail, LayeredSection, prompt, render_layers, seed_for


class LayeredTests(unittest.TestCase):
    def test_detail_anchors_and_content(self):
        section = LayeredSection(
            heading="Judgment",
            paragraphs=["First [C1].", "Second."],
            notes=[
                Detail(paragraph_index=2, heading="Condition", text="Specific [C2]."),
                Detail(paragraph_index=2, heading="Limit", text="Limit [C3]."),
            ],
        )
        body, full = render_layers(section)
        self.assertIn("Second. [Detail 1] [Detail 2]", body)
        self.assertNotIn("Specific", body)
        self.assertIn("Specific [C2].", full)
        self.assertIn("Detail 2: Limit", full)
        section.notes[0].paragraph_index = 3
        with self.assertRaises(ProjectError):
            render_layers(section)

    def test_factorial_arms(self):
        for arm in ARMS:
            self.assertIn(seed_for(arm), ("selective_analysis", "selective_brief"))
            self.assertIn("main narrative", prompt(arm))
        self.assertIn("individually navigable", prompt("analysis_notes"))
        self.assertIn("technical companion", prompt("analysis_companion"))
