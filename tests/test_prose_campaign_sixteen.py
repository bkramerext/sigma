"""Provider-free checks of comprehensive C16 projection."""

import unittest
from copy import deepcopy

from sigma.projects import ProjectError
from sigma.prose_campaign_sixteen import (
    ENDORSED,
    PROTECTED_IDS,
    Decision,
    PublicationEdits,
    project,
    units,
)


def fixture():
    draft = {
        "title": "Title",
        "abstract": "Abstract.",
        "problem_framing": ["Framing."],
        "methods": ["Methods."],
        "limitations": ["Limitations."],
        "conclusions": ["Conclusions."],
        "sections": [
            {"heading": f"Section {i}", "paragraphs": ["Paragraph."] * 4} for i in range(1, 6)
        ],
    }
    draft["sections"][3]["paragraphs"][1] = ENDORSED
    rows = [
        Decision(id=identifier, action="retain", replacement=None, categories=[], reason="fixture")
        for identifier in units(draft)
    ]
    return draft, rows


class BenchmarkTests(unittest.TestCase):
    def test_full_scope_and_no_mutation(self):
        source, rows = fixture()
        before = deepcopy(source)
        for row in rows:
            if row.id == "abstract":
                row.action = "replace"
                row.replacement = "Better abstract."
            if row.id == "s1.p1":
                row.action = "remove"
        candidate, coverage = project(source, PublicationEdits(decisions=rows))
        assert source == before
        assert candidate["abstract"] == "Better abstract."
        assert len(candidate["sections"][0]["paragraphs"]) == 3
        assert coverage["edited"] == 2
        assert coverage["reviewed"] == len(units(source))

    def test_incomplete_and_protected_coverage_fail(self):
        source, rows = fixture()
        with self.assertRaises(ProjectError):
            project(source, PublicationEdits(decisions=rows[:-1]))
        row = next(row for row in rows if row.id in PROTECTED_IDS)
        row.action = "replace"
        row.replacement = "Changed."
        with self.assertRaises(ProjectError):
            project(source, PublicationEdits(decisions=rows))

    def test_consolidated_conclusion_keeps_claim_links_and_body_deletions(self):
        source, _ = fixture()
        source["conclusions"] = ["First.", "Second.", "Third.", "Fourth."]
        source["conclusion_claim_ids"] = ["C1", "C2"]
        rows = [
            Decision(
                id=identifier, action="retain", replacement=None, categories=[], reason="fixture"
            )
            for identifier in units(source)
        ]
        before = deepcopy(source)
        for row in rows:
            if row.id == "conclusions.1":
                row.action = "replace"
                row.replacement = "Consolidated conclusion."
            elif row.id in {"conclusions.2", "conclusions.3", "conclusions.4", "s1.p4", "s5.p4"}:
                row.action = "remove"
        candidate, coverage = project(source, PublicationEdits(decisions=rows))
        assert candidate["conclusions"] == ["Consolidated conclusion."]
        assert candidate["conclusion_claim_ids"] == before["conclusion_claim_ids"]
        assert candidate["sections"][0]["paragraphs"] == before["sections"][0]["paragraphs"][:3]
        assert candidate["sections"][4]["paragraphs"] == before["sections"][4]["paragraphs"][:3]
        assert coverage["edited"] == 6
        assert len(coverage["removed"]) == 5
        assert source == before

    def test_cannot_delete_entire_conclusion(self):
        source, rows = fixture()
        next(row for row in rows if row.id == "conclusions.1").action = "remove"
        with self.assertRaisesRegex(ProjectError, "Cannot remove the entire conclusions field"):
            project(source, PublicationEdits(decisions=rows))

    def test_other_front_matter_removal_remains_forbidden(self):
        source, rows = fixture()
        next(row for row in rows if row.id == "limitations.1").action = "remove"
        with self.assertRaisesRegex(ProjectError, "Only redundant body or conclusion"):
            project(source, PublicationEdits(decisions=rows))
