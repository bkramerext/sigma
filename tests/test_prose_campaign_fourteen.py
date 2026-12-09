"""Provider-free checks of the C14 exact repair contract."""
from copy import deepcopy

import pytest

from sigma.projects import ProjectError
from sigma.prose_campaign_fourteen import ENDORSED, REPAIRS, repair


def fixture():
    source = {"sections": [
        {"heading": str(s), "paragraphs": ["Unchanged."] * 6} for s in range(5)
    ], "claims": [{"id": "C1"}]}
    source["sections"][3]["paragraphs"][1] = ENDORSED
    for s, p, old, _, _ in REPAIRS:
        source["sections"][s - 1]["paragraphs"][p - 1] = "Prefix. " + old + " Suffix."
    return source


def test_exact_repairs_preserve_every_other_field():
    source = fixture()
    untouched = deepcopy(source)
    candidate, edits = repair(source)
    assert source == untouched
    assert len(edits) == len(REPAIRS)
    assert candidate["claims"] == source["claims"]
    assert candidate["sections"][3]["paragraphs"][1] == ENDORSED
    changed = {(s, p) for s, p, *_ in REPAIRS}
    for s, (old, new) in enumerate(zip(source["sections"], candidate["sections"]), 1):
        assert old["heading"] == new["heading"]
        for p, (a, b) in enumerate(zip(old["paragraphs"], new["paragraphs"]), 1):
            assert (a != b) == ((s, p) in changed)


def test_changed_anchor_fails_closed():
    source = fixture()
    source["sections"][4]["paragraphs"][3] = "Different ending."
    with pytest.raises(ProjectError):
        repair(source)


def test_endorsed_sentence_cannot_disappear():
    source = fixture()
    source["sections"][3]["paragraphs"][1] = "Different sentence."
    with pytest.raises(ProjectError):
        repair(source)
