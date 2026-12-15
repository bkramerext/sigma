"""Atomic, idempotent Secondary promotion regression tests (#1544).

Only test the durable settings transition here; the router independently
verifies live authorization and model/Thinking eligibility before calling it.
"""

from pathlib import Path

import pytest

from sigma.provider_routing import Kind
from sigma.provider_settings import ProviderSettings
from sigma.reasoning_modes import ReasoningMode


@pytest.fixture
def store(tmp_path: Path) -> ProviderSettings:
    settings = ProviderSettings(tmp_path / "provider.sqlite", explicit_only=True)
    settings.initialize("owner")
    with settings._write() as db:
        db.execute(
            "UPDATE provider_selection SET requested=?,secondary_requested=? WHERE owner=?",
            ("broken-primary", "usable-secondary", "owner"),
        )
        db.execute(
            "INSERT INTO provider_preferences "
            "(owner,connection_id,revision,model_id,thinking_id) VALUES (?,?,?,?,?)",
            ("owner", "broken-primary", 1, "old-model", "low"),
        )
        db.execute(
            "INSERT INTO provider_secondary_preferences "
            "(owner,connection_id,revision,model_id,thinking_id) VALUES (?,?,?,?,?)",
            ("owner", "usable-secondary", 3, "new-model", "high"),
        )
    return settings


def promote(
    store: ProviderSettings,
    *,
    expected_revision: str = "1",
    expected_primary_id: str | None = "broken-primary",
    primary_preference_revision: str = "1",
    secondary_connection_id: str = "usable-secondary",
    secondary_preference_revision: str = "3",
    verified_kind: Kind = "gemini",
    verified_mode: ReasoningMode = "standard",
) -> bool:
    return store.promote_secondary(
        "owner",
        expected_revision=expected_revision,
        expected_primary_id=expected_primary_id,
        primary_preference_revision=primary_preference_revision,
        secondary_connection_id=secondary_connection_id,
        secondary_preference_revision=secondary_preference_revision,
        verified_kind=verified_kind,
        verified_mode=verified_mode,
    )


def test_primary_gets_secondary_complete_pmt_and_secondary_is_cleared(store):
    assert promote(store)
    primary = store.selection("owner")
    secondary = store.selection("owner", slot="secondary")
    pair = store.preference("owner", "usable-secondary")
    assert (primary.revision, primary.requested) == ("2", "usable-secondary")
    assert primary.model_selection_enabled
    assert dict(primary.last_selected)["gemini"] == "usable-secondary"
    assert secondary.requested is None
    assert (pair.model_id, pair.thinking_id) == ("new-model", "high")
    old = store.preference("owner", "broken-primary")
    assert (old.model_id, old.thinking_id) == ("old-model", "low")
    assert not promote(store)
    assert store.selection("owner").revision == "2"


@pytest.mark.parametrize(
    "overrides",
    [
        {"expected_revision": "0"},
        {"expected_primary_id": None},
        {"primary_preference_revision": "0"},
        {"secondary_connection_id": "wrong"},
        {"secondary_preference_revision": "2"},
    ],
)
def test_stale_promotion_has_no_mutation(store, overrides):
    assert not promote(store, **overrides)
    assert store.selection("owner").revision == "1"
    assert store.selection("owner").requested == "broken-primary"
    assert store.selection("owner", slot="secondary").requested == "usable-secondary"


def test_same_connection_promotes_secondary_thinking(tmp_path: Path):
    settings = ProviderSettings(tmp_path / "same.sqlite", explicit_only=True)
    settings.initialize("owner")
    with settings._write() as db:
        db.execute(
            "UPDATE provider_selection SET requested=?,secondary_requested=? WHERE owner=?",
            ("same", "same", "owner"),
        )
        db.execute(
            "INSERT INTO provider_preferences "
            "(owner,connection_id,revision,model_id,thinking_id) VALUES (?,?,?,?,?)",
            ("owner", "same", 1, "shared-model", "low"),
        )
        db.execute(
            "INSERT INTO provider_secondary_preferences "
            "(owner,connection_id,revision,model_id,thinking_id) VALUES (?,?,?,?,?)",
            ("owner", "same", 4, "shared-model", "high"),
        )
    assert settings.promote_secondary(
        "owner",
        expected_revision="1",
        expected_primary_id="same",
        primary_preference_revision="1",
        secondary_connection_id="same",
        secondary_preference_revision="4",
        verified_kind="chatgpt",
        verified_mode="standard",
    )
    assert settings.preference("owner", "same").thinking_id == "high"
    assert settings.selection("owner", slot="secondary").requested is None


def test_promotion_preserves_deliberately_disabled_model_selection(store):
    with store._write() as db:
        db.execute(
            "UPDATE provider_selection SET model_selection_enabled=0 WHERE owner=?",
            ("owner",),
        )
    assert not promote(store)
    assert not store.selection("owner").model_selection_enabled
    assert store.selection("owner").requested == "broken-primary"
    assert store.selection("owner", slot="secondary").requested == "usable-secondary"
    assert store.selection("owner").revision == "1"


def test_missing_secondary_pair_does_not_promote(store):
    with store._write() as db:
        db.execute(
            "DELETE FROM provider_secondary_preferences WHERE owner=?",
            ("owner",),
        )
    assert not promote(store, secondary_preference_revision="0")
    assert store.selection("owner").requested == "broken-primary"


def test_concurrent_primary_model_change_without_selection_bump_is_protected(store):
    with store._write() as db:
        db.execute(
            "UPDATE provider_preferences SET model_id=?,revision=revision+1 WHERE owner=?",
            ("new-primary-model", "owner"),
        )
    assert not promote(store)
    assert store.selection("owner").requested == "broken-primary"
    assert store.selection("owner", slot="secondary").requested == "usable-secondary"


def test_exact_verified_pro_mode_is_atomic_with_promotion(store):
    with store._write() as db:
        db.execute(
            "UPDATE provider_secondary_preferences SET mode_id='pro' WHERE owner=?",
            ("owner",),
        )
    assert not promote(store, verified_kind="chatgpt_sponsored")
    assert not promote(store, verified_mode="pro")
    assert not promote(
        store,
        verified_kind="chatgpt_sponsored",
        verified_mode="pro",
        secondary_preference_revision="2",
    )
    assert store.selection("owner").revision == "1"
    assert store.selection("owner", slot="secondary").requested == "usable-secondary"
    assert promote(store, verified_kind="chatgpt_sponsored", verified_mode="pro")
    pair = store.preference("owner", "usable-secondary")
    assert (pair.model_id, pair.thinking_id, pair.mode_id) == ("new-model", "high", "pro")
    assert store.selection("owner").revision == "2"
    assert store.selection("owner", slot="secondary").requested is None
