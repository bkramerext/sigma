"""The zero-defect gate cannot accept a relative tie with residual defects."""

from sigma.prose_campaign_nineteen import all_clear
from sigma.prose_campaign_ten import ANTIPATTERNS


def test_all_categories_must_be_clean():
    assert all_clear({"valid": True, "remaining_defects": {}})
    assert not all_clear({"valid": False, "remaining_defects": {}})
    assert not all_clear({"valid": True})
    for category in ANTIPATTERNS:
        assert not all_clear({"valid": True, "remaining_defects": {category: ["defect"]}})
