"""Provider-free checks of C14's protected passages and recovery gate."""

from copy import deepcopy
from hashlib import sha256

import pytest

from sigma import prose_campaign_fourteen as c14
from sigma.projects import ProjectError


def fixture(monkeypatch):
    source = {
        "sections": [{"heading": str(s), "paragraphs": ["Unchanged."] * 6} for s in range(5)],
        "claims": [{"id": "C1"}],
    }
    source["sections"][3]["paragraphs"][1] = c14.ENDORSED
    source["sections"][2]["paragraphs"][2] = "Concrete treaty coverage."
    source["sections"][4]["paragraphs"][0] = "Leaders explain decisions."
    # Synthetic source verifies the machinery without a private ONP archive.
    rows = []
    for s, p, _, new, reason in c14.REPAIRS:
        old = f"Original {s}/{p}."
        source["sections"][s - 1]["paragraphs"][p - 1] = old
        rows.append((s, p, sha256(old.encode()).hexdigest(), new, reason))
    monkeypatch.setattr(c14, "REPAIRS", tuple(rows))
    return source


def test_exact_repairs_preserve_every_other_field(monkeypatch):
    source = fixture(monkeypatch)
    untouched = deepcopy(source)
    candidate, edits = c14.repair(source)
    assert source == untouched
    assert len(edits) == len(c14.REPAIRS)
    assert candidate["claims"] == source["claims"]
    changed = {(s, p) for s, p, *_ in c14.REPAIRS}
    for s, (old, new) in enumerate(zip(source["sections"], candidate["sections"]), 1):
        assert old["heading"] == new["heading"]
        for p, (a, b) in enumerate(zip(old["paragraphs"], new["paragraphs"]), 1):
            assert (a != b) == ((s, p) in changed)
    for s, p in c14.PROTECTED_PARAGRAPHS:
        assert (
            candidate["sections"][s - 1]["paragraphs"][p - 1]
            == (source["sections"][s - 1]["paragraphs"][p - 1])
        )


def test_changed_anchor_fails_closed(monkeypatch):
    source = fixture(monkeypatch)
    source["sections"][4]["paragraphs"][3] = "Different ending."
    with pytest.raises(ProjectError):
        c14.repair(source)


def test_endorsed_sentence_cannot_disappear(monkeypatch):
    source = fixture(monkeypatch)
    source["sections"][3]["paragraphs"][1] = "Different sentence."
    with pytest.raises(ProjectError):
        c14.repair(source)


def test_protected_passage_cannot_be_targeted(monkeypatch):
    source = fixture(monkeypatch)
    old = source["sections"][2]["paragraphs"][2]
    monkeypatch.setattr(
        c14, "REPAIRS", ((3, 3, sha256(old.encode()).hexdigest(), "Changed.", "fixture"),)
    )
    with pytest.raises(ProjectError):
        c14.repair(source)


def test_recovery_requires_every_previous_win():
    audit = {
        "passed": True,
        "comparisons": {name: "win" for name in c14.REQUIRED_WINS},
    }
    assert c14.recovery_gate(audit)["passed"]
    for name in c14.REQUIRED_WINS:
        weakened = deepcopy(audit)
        weakened["comparisons"][name] = "tie"
        assert not c14.recovery_gate(weakened)["passed"]
        assert c14.recovery_gate(weakened)["missing_wins"] == [name]
