"""Provider-free comprehensive C13 coverage tests."""

import pytest

from sigma.projects import ProjectError
from sigma.prose_campaign_ten import (
    ComprehensiveEdits,
    CoverageEntry,
    HeadingEdit,
    ParagraphEdit,
    verify_coverage,
)


def test_coverage_requires_every_heading_and_paragraph():
    original = {"sections": [{"paragraphs": ["first", "second"]}]}
    response = ComprehensiveEdits(
        edits=[
            ParagraphEdit(
                section_index=1, paragraph_index=2, replacement="revised", reason="clearer"
            )
        ],
        headings=[],
        coverage=[
            CoverageEntry(section_index=1, paragraph_index=0, status="retained"),
            CoverageEntry(section_index=1, paragraph_index=1, status="retained"),
            CoverageEntry(section_index=1, paragraph_index=2, status="edited"),
        ],
    )
    assert verify_coverage(original, response) == {"reviewed": 3, "edited": 1, "retained": 2}
    response.coverage.pop()
    with pytest.raises(ProjectError):
        verify_coverage(original, response)


def test_coverage_cannot_claim_unchanged_heading_was_edited():
    original = {"sections": [{"paragraphs": ["first"]}]}
    response = ComprehensiveEdits(
        edits=[],
        headings=[HeadingEdit(section_index=1, replacement="New", reason="clearer")],
        coverage=[
            CoverageEntry(section_index=1, paragraph_index=0, status="retained"),
            CoverageEntry(section_index=1, paragraph_index=1, status="retained"),
        ],
    )
    with pytest.raises(ProjectError):
        verify_coverage(original, response)
