"""Shared actual browser assertions for the authorized project knowledge surface."""

from __future__ import annotations

import re
from typing import Any

from playwright.sync_api import Page, expect


def assert_label_tooltip(page, label, expected: str) -> None:
    expect(label).to_have_attribute("data-tooltip", expected)
    expect(label).not_to_have_attribute("title", re.compile(".*"))
    tooltip = page.locator("#sigma-ui-tooltip")
    page.mouse.move(0, 0)
    label.hover()
    assert label.evaluate("el => el.matches(':hover')")
    expect(tooltip).to_have_text(expected)
    page.mouse.move(0, 0)
    expect(tooltip).not_to_be_visible()
    # A mouse interaction does not necessarily activate :focus-visible.
    # Traverse away and back using the actual sequential keyboard order.
    label.focus()
    page.keyboard.press("Shift+Tab")
    expect(label).not_to_be_focused()
    page.keyboard.press("Tab")
    expect(label).to_be_focused()
    assert label.evaluate("el => el.matches(':focus-visible')")
    expect(tooltip).to_have_text(expected)
    label.evaluate("el => el.blur()")


def assert_source_quality(page: Page, expected_rows: list[dict[str, Any]]) -> None:
    """Call after opening the knowledge disclosure with a real saved fixture."""
    group = page.get_by_test_id("knowledge-source-disclosure")
    expect(group).to_be_visible()
    if group.get_attribute("open") is None:
        group.locator(":scope > summary").click()
    section = page.get_by_role("region", name="Source quality", exact=True)
    expect(section).to_be_visible()
    expect(
        section.get_by_text("Saved transport and extraction status", exact=False)
    ).to_be_visible()
    details = section.locator(":scope > details")
    expect(details).to_have_count(len(expected_rows))
    for index, expected in enumerate(expected_rows):
        row = details.nth(index)
        summary = row.locator(":scope > summary")
        for field in ("source_id", "retrieval_status", "extraction_state", "current_use_status"):
            value = expected[field]
            if value:
                expect(summary).to_contain_text(value.replace("_", " "))
        summary.focus()
        summary.press("Enter")
        expect(row).to_have_attribute("open", "")
        for field in ("session_id", "content_sha256", "extract_sha256"):
            if expected[field]:
                expect(row.get_by_text(expected[field], exact=True).first).to_be_visible()
        for label in (
            "Saved session",
            "Source origin",
            "Document version",
            "Extract version",
            "Publication date",
            "Retrieval date",
            "Extraction reason",
            "Saved extract remainder",
            "Inspection provenance",
            "Audit coverage",
        ):
            term = row.locator("dt").get_by_text(label, exact=True)
            expect(term).to_have_attribute("data-tooltip", re.compile(".+"))
            expect(term).to_have_attribute("tabindex", "0")
        if index == 0:
            for label, expected_tip in (
                (
                    "Document version",
                    "A hash of the contents of the original document SIGMA retrieved.",
                ),
                (
                    "Extract version",
                    "A hash of the text SIGMA extracted from that document for research use.",
                ),
            ):
                assert_label_tooltip(page, row.get_by_text(label, exact=True), expected_tip)
        for label, field in (
            ("Distinct supplied passages", "supplied_passage_ids"),
            ("Cited passages", "cited_passage_ids"),
            ("Model-reported inspected passages", "claimed_inspected_passage_ids"),
        ):
            ids = expected[field]
            count = "unknown" if ids is None else str(len(ids))
            passage_count = row.get_by_text(f"{label}: {count}", exact=True)
            expect(passage_count).to_be_visible()
            if ids:
                inventory = row.locator("details").filter(
                    has=page.locator("summary").filter(has_text=label)
                )
                expect(inventory).not_to_have_attribute("open", "")
                expect(inventory.locator("li").first).not_to_be_visible()
                inventory.locator(":scope > summary").click()
                for identifier in ids:
                    expect(inventory.get_by_text(identifier, exact=True).first).to_be_visible()
        expect(
            row.get_by_text("independent verification not established", exact=False)
        ).to_be_visible()
        if expected["current_use_status"] != "eligible":
            expect(
                row.get_by_text("Current passage eligibility not established", exact=False)
            ).to_be_visible()
        summary.focus()
        summary.press("Enter")
        expect(row).not_to_have_attribute("open", "")
    page.set_viewport_size({"width": 320, "height": 900})
    assert section.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
