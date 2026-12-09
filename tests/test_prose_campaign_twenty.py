"""Provider-free checks of C20's strict zero-residual acceptance helper."""

from sigma.prose_campaign_ten import ANTIPATTERNS
from sigma.prose_campaign_twenty import all_clear


def test_all_categories_must_be_clean():
    assert all_clear({"valid": True, "remaining_defects": {}})
    assert not all_clear({"valid": False, "remaining_defects": {}})
    assert not all_clear({"valid": True})
    for category in ANTIPATTERNS:
        assert not all_clear({"valid": True, "remaining_defects": {category: ["defect"]}})
