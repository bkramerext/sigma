"""Independent browser assertions for #1537.

These assertions operate on real rendered SIGMA controls and accepted HTTP
readbacks. The settings/transcript fixture adapters are wired separately once
the owning lanes publish their actual HTTP and DOM contracts. Never run these
against substitute product UI or count an uninvoked helper as a browser pass.
"""

from dataclasses import dataclass
from typing import Literal

from playwright.sync_api import Locator, Page, expect


@dataclass(frozen=True)
class SlotPMT:
    """Compare authoritative connection IDs as well as model and thinking IDs."""

    connection_id: str
    model_id: str
    thinking_id: str
    sponsored: bool


@dataclass(frozen=True)
class SettingsReadback:
    revision: str
    enabled: bool
    primary: SlotPMT | None
    secondary: SlotPMT | None
    primary_preference_revision: str | None = None
    secondary_preference_revision: str | None = None


def assert_slot_edit(
    before: SettingsReadback,
    after: SettingsReadback,
    slot: Literal["primary", "secondary"],
    expected: SlotPMT,
) -> None:
    """The nonedited slot and master cannot change during a one-slot edit."""
    assert after.enabled == before.enabled
    assert (
        after.revision != before.revision
        or (
            slot == "primary"
            and after.primary_preference_revision != before.primary_preference_revision
        )
        or (
            slot == "secondary"
            and after.secondary_preference_revision != before.secondary_preference_revision
        )
    )
    if slot == "primary":
        assert after.primary == expected
        assert after.secondary == before.secondary
        assert after.secondary_preference_revision == before.secondary_preference_revision
    else:
        assert after.secondary == expected
        assert after.primary == before.primary
        assert after.primary_preference_revision == before.primary_preference_revision


def assert_full_swap(
    before: SettingsReadback, after: SettingsReadback, mutation_count: int
) -> None:
    """Only the configured/configured case is approved for this assertion."""
    assert before.enabled and after.enabled
    assert before.primary is not None and before.secondary is not None
    assert before.primary != before.secondary, "Fixture must distinguish both slots"
    assert mutation_count == 1, "Swap must be one atomic mutation, not two slot writes"
    assert after.primary == before.secondary
    assert after.secondary == before.primary
    assert after.revision != before.revision


def assert_unchanged(before: SettingsReadback, after: SettingsReadback) -> None:
    """Use after cancellation/rejection, not after a successful unrelated edit."""
    assert after == before


def assert_master_controls(
    primary_tab: Locator, secondary_tab: Locator, master: Locator, *, enabled: bool
) -> None:
    """Use the real accessible controls supplied by the settings fixture."""
    expect(primary_tab).to_be_visible()
    expect(primary_tab).to_be_enabled()
    expect(secondary_tab).to_be_visible()
    expect(master).to_be_visible()
    if enabled:
        expect(master).to_be_checked()
        expect(secondary_tab).to_be_enabled()
    else:
        expect(master).not_to_be_checked()
        expect(secondary_tab).to_be_disabled()


def assert_secondary_controls(dialog: Locator, secondary_master: Locator, swap: Locator) -> None:
    # Check the actual dialog, not a mock implementation of the wording.
    secondary = dialog.get_by_role("tab", name="Secondary", exact=True)
    expect(secondary).to_have_attribute(
        "data-tooltip",
        "Used for Skeptic, Supervisor and the second co-investigator in Brainstorm. If unconfigured, Primary is used.",
    )
    expect(secondary_master).to_have_count(0)
    expect(swap).to_have_accessible_name("Swap with Primary")


def assert_no_effective_secondary(
    *,
    configured: bool,
    effective: SlotPMT | None,
    primary: SlotPMT | None,
    available: bool,
    master_enabled: bool,
) -> None:
    """Absent may resolve Primary; configured but unavailable must never fall back.

    Read the effective role selection from the actual fixture's authoritative
    projection, not from the current settings dialog label.
    """
    if not master_enabled:
        assert effective is None
    elif not configured:
        assert primary is not None, "Fallback fixture must have an available Primary"
        assert effective == primary
    else:
        assert not available, "This assertion covers unavailable configuration only"
        assert effective is None


def transcript_entry(page: Page, entry_id: str) -> Locator:
    # Reuse the stable entry identity already exercised by
    # browser_checks/transcript_reconciliation.py.
    entry = page.locator("[data-transcript-entry]").filter(
        has=page.locator("button[aria-expanded]")
    )
    # An entry id comes from the test fixture, never a transport model string.
    exact = page.locator(f'[data-transcript-entry="{entry_id}"]')
    expect(exact).to_have_count(1)
    expect(entry.and_(exact)).to_be_visible()
    return exact


def assert_actual_pmt(
    entry: Locator,
    expected: str | None,
    *,
    not_current: str | None = None,
    forbidden_display: tuple[str, ...] = (),
) -> None:
    """Inspect reader-facing heading/metadata, not raw provider response JSON."""
    heading = entry.locator(".session-transcript-entry-heading")
    metadata = entry.locator(".session-transcript-entry-metadata")
    visible = heading.or_(metadata)
    expect(heading).to_be_visible()
    if expected is not None:
        expect(visible.filter(has_text=expected).first).to_be_visible()
    else:
        assert not_current or forbidden_display, (
            "Supply known incorrect labels for unknown provenance"
        )
    if not_current is not None and not_current != expected:
        expect(visible.filter(has_text=not_current)).to_have_count(0)
    for label in forbidden_display:
        expect(visible.filter(has_text=label)).to_have_count(0)


def assert_brainstorm_message(
    entry: Locator, text: str, pmt: str, *, forbidden_display: tuple[str, ...] = ()
) -> None:
    """One completed contribution, not a generated research-role schema."""
    assert_actual_pmt(entry, pmt, forbidden_display=forbidden_display)
    disclosure = entry.locator("button[aria-expanded]")
    expect(disclosure).to_have_count(1)
    if disclosure.get_attribute("aria-expanded") == "false":
        disclosure.click()
    expect(disclosure).to_have_attribute("aria-expanded", "true")
    # The existing transcript's plain-text mode is lossless. Use the actual
    # saved reader-facing contribution, not a raw provider-response envelope.
    plain = entry.locator(".session-transcript-plain")
    expect(plain).to_have_count(1)
    expect(plain).to_have_text(text)
