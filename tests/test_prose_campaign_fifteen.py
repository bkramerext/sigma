"""Check the C15 preservation gate independently of provider access."""

from copy import deepcopy

from sigma.prose_campaign_fifteen import PROTECTED_HASHES, REPAIRS, preservation_gate


def fixture():
    case = {
        "calibrated": True,
        "candidate_purpose": {"accepted": True, "usefulness": "high"},
        "candidate_reading": {"material_misunderstandings": []},
        "style": {"outcome": "tie"},
        "comparisons": {str(i): "tie" for i in range(5)},
    }
    audit = {
        "valid": True,
        "comparisons": {"personification": "tie"},
        "introduced_defects": {},
        "residual_known_defect": False,
    }
    return case, audit


def test_tie_can_preserve_prior_quality():
    case, audit = fixture()
    assert preservation_gate(case, audit)


def test_no_new_defect_or_category_loss_is_permitted():
    case, audit = fixture()
    bad = deepcopy(audit)
    bad["introduced_defects"] = {"personification": ["new defect"]}
    assert not preservation_gate(case, bad)
    bad = deepcopy(audit)
    bad["comparisons"]["personification"] = "loss"
    assert not preservation_gate(case, bad)


def test_editorial_loss_and_accuracy_failure_are_not_permitted():
    case, audit = fixture()
    bad = deepcopy(case)
    bad["comparisons"]["0"] = "loss"
    assert not preservation_gate(bad, audit)
    bad = deepcopy(case)
    bad["candidate_purpose"]["accepted"] = False
    assert not preservation_gate(bad, audit)


def test_repair_fingerprints_are_full_sha256_digests():
    for fingerprint in (*PROTECTED_HASHES, *(row[2] for row in REPAIRS)):
        assert len(fingerprint) == 64
        assert all(c in "0123456789abcdef" for c in fingerprint)
