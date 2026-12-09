"""Provider-free checks of comprehensive C16 projection."""
from copy import deepcopy

import pytest

from sigma.projects import ProjectError
from sigma.prose_campaign_sixteen import (
    ENDORSED, PROTECTED_IDS, Decision, PublicationEdits, project, units,
)


def fixture():
    draft = {
        "title": "Title", "abstract": "Abstract.", "problem_framing": ["Framing."],
        "methods": ["Methods."], "limitations": ["Limitations."],
        "conclusions": ["Conclusions."], "sections": [
            {"heading": f"Section {i}", "paragraphs": ["Paragraph."] * 4}
            for i in range(1, 6)
        ],
    }
    draft["sections"][3]["paragraphs"][1] = ENDORSED
    rows = [
        Decision(id=identifier, action="retain", replacement=None,
                 categories=[], reason="fixture")
        for identifier in units(draft)
    ]
    return draft, rows


def test_full_scope_and_no_mutation():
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


def test_incomplete_and_protected_coverage_fail():
    source, rows = fixture()
    with pytest.raises(ProjectError):
        project(source, PublicationEdits(decisions=rows[:-1]))
    row = next(row for row in rows if row.id in PROTECTED_IDS)
    row.action = "replace"
    row.replacement = "Changed."
    with pytest.raises(ProjectError):
        project(source, PublicationEdits(decisions=rows))
