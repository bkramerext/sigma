"""Shared actual browser assertions for the authorized project knowledge surface."""

from __future__ import annotations

from typing import Any

from playwright.sync_api import Page, expect


def assert_source_quality(page: Page, expected_rows: list[dict[str, Any]]) -> None:
    """Call after opening the knowledge disclosure with a real saved fixture."""
    section = page.get_by_role("region", name="Source quality", exact=True)
    expect(section).to_be_visible()
    expect(
        section.get_by_text("Saved transport and extraction status", exact=False)
    ).to_be_visible()
    details = section.locator("details")
    expect(details).to_have_count(len(expected_rows))
    for index, expected in enumerate(expected_rows):
        row = details.nth(index)
        summary = row.locator("summary")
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
        for label, field in (
            ("Distinct supplied passages", "supplied_passage_ids"),
            ("Cited passages", "cited_passage_ids"),
            ("Model-reported inspected passages", "claimed_inspected_passage_ids"),
        ):
            ids = expected[field]
            count = "unknown" if ids is None else str(len(ids))
            expect(row.get_by_text(f"{label}: {count}", exact=True)).to_be_visible()
            for identifier in ids or []:
                expect(row.get_by_text(identifier, exact=True).first).to_be_visible()
        expect(
            row.get_by_text("independent verification not established", exact=False)
        ).to_be_visible()
        if expected["current_use_status"] != "eligible":
            expect(
                row.get_by_text("Current passage eligibility not established", exact=False)
            ).to_be_visible()
        summary.press("Enter")
        expect(row).not_to_have_attribute("open", "")
    page.set_viewport_size({"width": 320, "height": 900})
    assert section.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
