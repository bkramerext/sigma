"""Exercise real persisted-step projection and the real transcript reader.

No provider call or fake reader implementation. Serve production projection
from deterministic saved records; this deliberately covers the saved-only
reconciliation path, independently of raw provider event retention.
"""

import os
from copy import deepcopy
from urllib.parse import urlsplit

from dual_pmt_assertions import assert_actual_pmt, assert_brainstorm_message, transcript_entry
from playwright.sync_api import expect, sync_playwright

from sigma.session_log import transcript_saved_steps

UI = os.environ.get("SIGMA_BROWSER_BASE_URL", "http://127.0.0.1:5173").rstrip("/")
STRATEGY = "11111111-2222-3333-4444-555555555555"
STAMP = "2026-12-14T20:00:00Z"
FIRST = "An initial construction.\n\nCheck the boundary $x=0$."
SECOND = "A different construction.\n\nThe previous boundary case is useful."
SOL = {"provider": "openai", "model": "gpt-6.1-sol", "thinking": "high", "sponsored": True}
NEON = {"provider": "vertex", "model": "gemini-4-neon", "thinking": "medium", "sponsored": False}
FORBIDDEN = ("ChatGPT Sponsored:", "gpt-6.1-sol", "gemini-4-neon", "Gemini:Argon:Low")


def step(identifier, role, cycle, output, *, pmt=None, brainstorm=False):
    row = {
        "id": identifier,
        "role": role,
        "status": "completed",
        "strategy_id": STRATEGY,
        "cycle": cycle,
        "started_at": STAMP,
        "finished_at": STAMP,
        "output": output,
    }
    if pmt is not None:
        row["pmt"] = deepcopy(pmt)
    if brainstorm:
        row.update(brainstorm_mode=True, brainstorm_message_version=1)
    return row


def snapshot(name):
    brainstorm = name == "brainstorm"
    if brainstorm:
        steps = [
            step("first", "investigator", 1, {"message": FIRST}, pmt=SOL, brainstorm=True),
            step("second", "skeptic", 1, {"message": SECOND}, pmt=NEON, brainstorm=True),
        ]
    else:
        steps = [
            step("investigator", "investigator", 1, {"claim": "Original research."}, pmt=SOL),
            step("skeptic", "skeptic", 1, {"assessment": "Original critique."}, pmt=NEON),
            step("historical", "investigator", 2, {"claim": "Unknown historical PMT."}),
        ]
    saved = {"steps": steps, "strategy_id": STRATEGY}
    if brainstorm:
        saved["brainstorm_message_version"] = 1
    before = deepcopy(saved)
    projected = transcript_saved_steps(saved)
    assert saved == before, "Reader must not mutate the accepted record"
    assert len(projected) == len(steps)
    return {
        "events": [],
        "cursor": 0,
        "transcript_state": projected,
        "transcript_state_version": name + "-saved",
        "short_name": "Brainstorm fixture" if brainstorm else "Research fixture",
        "project_title": "Brainstorm fixture" if brainstorm else "Research fixture",
        "project_id": "fixture-" + name,
        "session": {
            "number": 1,
            "status": "completed",
            "session_settings": {"brainstorm_mode": brainstorm},
        },
    }


def main():
    # The actual Python projection must preserve messages and recorded PMT.
    research = snapshot("research")
    brainstorm = snapshot("brainstorm")
    assert [row.get("pmt_label") for row in research["transcript_state"]] == [
        "ChatGPT:Sol:High",
        "Gemini:Neon:Medium",
        None,
    ]
    assert [row.get("text") for row in brainstorm["transcript_state"]] == [FIRST, SECOND]
    assert all(row.get("brainstorm_message_version") == 1 for row in brainstorm["transcript_state"])
    responses = {"research": research, "brainstorm": brainstorm}
    escaped = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get(
                "SIGMA_BROWSER_EXECUTABLE", playwright.chromium.executable_path
            ),
            headless=True,
        )
        try:
            page = browser.new_page(
                service_workers="block", viewport={"width": 1200, "height": 900}
            )

            def route_request(route):
                url = urlsplit(route.request.url)
                origin = urlsplit(UI)
                if (url.scheme, url.netloc) != (origin.scheme, origin.netloc):
                    escaped.append(route.request.url)
                    route.abort()
                    return
                if url.path.startswith("/api/"):
                    for name, data in responses.items():
                        if (
                            url.path == f"/api/projects/research-sessions/{name}/log"
                            and route.request.method == "GET"
                        ):
                            route.fulfill(status=200, json=data)
                            return
                    escaped.append(route.request.url)
                    route.abort()
                    return
                route.continue_()

            page.route("**/*", route_request)

            def open_transcript(name):
                page.goto(
                    UI + f"/tests/dual-pmt-transcript.html?session_log={name}&path=/fixture/{name}"
                )
                expect(page).to_have_title(
                    "Brainstorm fixture, Session 1"
                    if name == "brainstorm"
                    else "Research fixture, Session 1"
                )

            open_transcript("research")
            investigator = transcript_entry(page, "saved-investigator")
            skeptic = transcript_entry(page, "saved-skeptic")
            historical = transcript_entry(page, "saved-historical")
            expect(investigator.locator(".chat-disclosure-button strong")).to_contain_text(
                "Investigator"
            )
            expect(skeptic.locator(".chat-disclosure-button strong")).to_contain_text("Skeptic")
            assert_actual_pmt(investigator, "ChatGPT:Sol:High", forbidden_display=FORBIDDEN)
            assert_actual_pmt(skeptic, "Gemini:Neon:Medium", forbidden_display=FORBIDDEN)
            assert_actual_pmt(
                historical,
                None,
                forbidden_display=FORBIDDEN + ("ChatGPT:Sol:High", "Gemini:Neon:Medium"),
            )

            # Reopen historical records independently of the current dialog.
            # No current preferences are needed to render the saved labels.
            for _ in range(2):
                open_transcript("brainstorm")
                first = transcript_entry(page, "saved-first")
                second = transcript_entry(page, "saved-second")
                expect(first.locator(".chat-disclosure-button strong")).to_contain_text("AI #1")
                expect(second.locator(".chat-disclosure-button strong")).to_contain_text("AI #2")
                assert_brainstorm_message(
                    first, FIRST, "ChatGPT:Sol:High", forbidden_display=FORBIDDEN
                )
                assert_brainstorm_message(
                    second, SECOND, "Gemini:Neon:Medium", forbidden_display=FORBIDDEN
                )
                assert page.locator(
                    '[data-transcript-entry="saved-first"], [data-transcript-entry="saved-second"]'
                ).evaluate_all("(rows) => rows.map(row => row.dataset.transcriptEntry)") == [
                    "saved-first",
                    "saved-second",
                ]
                assert not escaped, escaped
            print("Dual-PMT saved transcript browser acceptance passed", flush=True)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
