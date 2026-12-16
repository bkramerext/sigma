"""Real Chrome acceptance for paused-session explanations and safe resume guidance."""

import json
import os
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

REPO = Path(__file__).resolve().parents[1]
ARCHIVE = (
    REPO
    / "docs/evaluations/fixtures/t17-8-answer-free/live-session-91e96112-27ce-412e-841f-5cbf67cbba75.json"
)
CHROME = os.environ.get(
    "SIGMA_BROWSER_EXECUTABLE", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
)


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_for(url: str, process: subprocess.Popen) -> None:
    import urllib.error
    import urllib.request

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"Isolated server exited with status {process.returncode}")
        try:
            with urllib.request.urlopen(url, timeout=1):
                return
        except (OSError, urllib.error.URLError):
            time.sleep(0.1)
    raise AssertionError(f"Isolated server did not become ready: {url}")


with tempfile.TemporaryDirectory(prefix="sigma-t95-browser-") as temporary:
    root = Path(temporary)
    project_path = root / "paused-project.sigma"
    sessions_path = project_path / "research-sessions"
    sessions_path.mkdir(parents=True)
    export = json.loads(ARCHIVE.read_text(encoding="utf-8"))
    project, session = export["project"], export["research_sessions"][0]
    session["status"] = "paused"
    session["message"] = (
        "Backend restarted before the session completed. In-flight provider calls are interrupted and will not be retried automatically."
    )
    session["current_action"] = "Paused after backend restart"
    if session.get("steps"):
        session["steps"][-1].update(
            {
                "status": "interrupted",
                "failure_kind": "interrupted",
                "interruption_reason": "backend_restart",
            }
        )
    (project_path / "project.json").write_text(json.dumps(project), encoding="utf-8")
    session["project_path"] = str(project_path.resolve())
    (sessions_path / f"{session['id']}.json").write_text(
        json.dumps(session, separators=(",", ":")), encoding="utf-8"
    )
    pause_cases = [
        (
            "Manual pause",
            "Paused by user. A dispatched provider request may still consume allowance.",
            "Paused",
        ),
        (
            "Context limit",
            "Research context exceeded the 256 KB UTF-8 byte limit; no provider call was made.",
            "Paused · context limit",
        ),
        ("Wall-clock limit", "Configured session duration reached.", "Paused · wall-clock limit"),
        (
            "Cost limit",
            "Configured cost limit reached; research remains paused.",
            "Paused · cost limit",
        ),
        (
            "Connection change",
            "AI account or billing identity changed; research remains paused.",
            "Paused",
        ),
        ("Project change", "Project or strategy changed; research remains paused.", "Paused"),
        ("Other guard", "A guarded session condition requires review.", "Paused"),
    ]
    for number, (label, message, action) in enumerate(pause_cases, start=2):
        variant = json.loads(json.dumps(session))
        variant_id = str(uuid4())
        variant.update(
            {
                "id": variant_id,
                "session_number": number,
                "strategy_title": label,
                "status": "paused",
                "message": message,
                "current_action": action,
                "steps": [],
                "strategy_runs": [],
            }
        )
        (sessions_path / f"{variant_id}.json").write_text(
            json.dumps(variant, separators=(",", ":")), encoding="utf-8"
        )

    early = json.loads(json.dumps(session))
    early_id = str(uuid4())
    early.update(
        {
            "id": early_id,
            "session_number": 9,
            "strategy_title": "Evidence-led early completion",
            "status": "ended",
            "calls_used": 7,
            "call_limit": 30,
            "cycle": 2,
            "cycle_limit": 3,
            "configured_duration_limit_minutes": 60,
            "duration_limit_minutes": 15,
            "termination_reason_code": "research_completed_early",
            "message": (
                "Research completed early after 7 of 30 available turns. The strategy review "
                "supported stopping because the bounded derivation was complete. Findings "
                "remain unverified research results."
            ),
            "current_action": "Completed · evidence-led early stop",
        }
    )
    (sessions_path / f"{early_id}.json").write_text(
        json.dumps(early, separators=(",", ":")), encoding="utf-8"
    )

    interrupted = json.loads(json.dumps(session))
    interrupted_id = str(uuid4())
    saved_count = len(interrupted.get("artifacts", []))
    interrupted.update(
        {
            "id": interrupted_id,
            "session_number": 10,
            "strategy_title": "Interrupted provider work",
            "status": "ended",
            "calls_used": 7,
            "call_limit": 30,
            "cycle": 2,
            "cycle_limit": 3,
            "configured_duration_limit_minutes": 60,
            "duration_limit_minutes": 15,
            "termination_reason_code": "provider_or_strategy_failure",
            "message": (
                "Research stopped early after 7 of 30 available turns (round 2 of 3). "
                f"Provider response timed out; {saved_count} findings were preserved. "
                "Research is incomplete. Review the saved attempts before continuing."
            ),
            "current_action": "Ended · research incomplete",
        }
    )
    (sessions_path / f"{interrupted_id}.json").write_text(
        json.dumps(interrupted, separators=(",", ":")), encoding="utf-8"
    )

    timed = json.loads(json.dumps(session))
    timed_id = str(uuid4())
    timed.update(
        {
            "id": timed_id,
            "session_number": 11,
            "strategy_title": "Time ceiling reached",
            "status": "ended",
            "calls_used": 5,
            "call_limit": 30,
            "cycle": 2,
            "cycle_limit": 3,
            "configured_duration_limit_minutes": 60,
            "duration_limit_minutes": 15,
            "termination_reason_code": "time_limit_reached",
            "message": (
                "Research stopped after 5 of 30 available turns (round 2 of 3). The effective time ceiling "
                "of 15 minutes (project setting: 60 minutes) stopped further research. 2 findings were "
                "preserved; research is incomplete."
            ),
            "current_action": "Ended · time ceiling",
        }
    )
    (sessions_path / f"{timed_id}.json").write_text(
        json.dumps(timed, separators=(",", ":")), encoding="utf-8"
    )

    # Historical ONP-style session: 12 accepted roles across two strategies
    # and three rounds, with a separate 18-attempt allowance and the old
    # round_limit_reached termination code. No research turn remains to resume.
    completed_protocol = json.loads(json.dumps(session))
    completed_protocol_id = str(uuid4())
    protocol_strategy_ids = [str(uuid4()), str(uuid4())]
    protocol_steps = [
        {
            "id": str(uuid4()),
            "strategy_id": strategy_id,
            "role": role,
            "cycle": cycle,
            "status": "completed",
            "started_at": "2026-01-01T00:00:00+00:00",
            "call_number": number,
        }
        for number, (strategy_id, cycle, role) in enumerate(
            (
                (strategy_id, cycle, role)
                for strategy_id in protocol_strategy_ids
                for cycle in range(1, 4)
                for role in ("investigator", "skeptic")
            ),
            start=1,
        )
    ]
    completed_protocol.update(
        {
            "id": completed_protocol_id,
            "session_number": 12,
            "strategy_ids": protocol_strategy_ids,
            "strategy_runs": [
                {
                    "strategy_id": strategy_id,
                    "strategy_title": f"Accepted strategy {index}",
                    "status": "ended",
                    "current_action": "Ended · round limit",
                    "current_question": "",
                    "cycle": 3,
                    "calls_used": 6,
                    "artifacts": [],
                }
                for index, strategy_id in enumerate(protocol_strategy_ids, start=1)
            ],
            "status": "ended",
            "termination_reason_code": "round_limit_reached",
            "current_action": "Ended · research incomplete",
            "cycle": 3,
            "cycle_limit": 3,
            "calls_used": 12,
            "call_limit": 18,
            "steps": protocol_steps,
        }
    )
    (sessions_path / f"{completed_protocol_id}.json").write_text(
        json.dumps(completed_protocol, separators=(",", ":")), encoding="utf-8"
    )
    incomplete_protocol = json.loads(json.dumps(completed_protocol))
    incomplete_protocol_id = str(uuid4())
    incomplete_protocol.update(
        {
            "id": incomplete_protocol_id,
            "session_number": 13,
            "calls_used": 11,
            "steps": protocol_steps[:-1],
        }
    )
    (sessions_path / f"{incomplete_protocol_id}.json").write_text(
        json.dumps(incomplete_protocol, separators=(",", ":")), encoding="utf-8"
    )

    # Build a second project through the real worker and strictly offline HTTP.
    # It is not a hand-authored API response or a mutated legacy status label.
    parked_path = root / "adaptive-parked.sigma"
    generated = subprocess.run(
        [
            "uv",
            "run",
            "--project",
            str(REPO),
            "python",
            "-c",
            (
                "import asyncio, sys; from pathlib import Path; "
                "sys.path.insert(0, sys.argv[1]); "
                "from test_research_adaptive_schedule import create_parked_browser_fixture; "
                "print(asyncio.run(create_parked_browser_fixture(Path(sys.argv[2]))))"
            ),
            str(REPO / "tests"),
            str(parked_path),
        ],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
        timeout=90,
    )
    parked_id = generated.stdout.strip().splitlines()[-1]
    parked_record_path = parked_path / "research-sessions" / f"{parked_id}.json"
    parked_bytes = parked_record_path.read_bytes()
    parked_record = json.loads(parked_bytes)
    assert parked_record["termination_reason_code"] == "adaptive_dependencies_parked"

    api_port, ui_port = free_port(), free_port()
    while api_port == ui_port:
        ui_port = free_port()
    api_url, ui_url = f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{ui_port}"
    environment = os.environ.copy()
    environment["SIGMA_PROJECTS_ROOT"] = str(root)
    api = subprocess.Popen(
        [
            "uv",
            "run",
            "--project",
            str(REPO),
            "python",
            "-m",
            "uvicorn",
            "sigma.server:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(api_port),
        ],
        cwd=REPO,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    environment["SIGMA_API_TARGET"] = api_url
    ui = subprocess.Popen(
        [
            "npm",
            "--prefix",
            str(REPO / "frontend"),
            "run",
            "dev",
            "--",
            "--host",
            "127.0.0.1",
            "--port",
            str(ui_port),
        ],
        cwd=REPO,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_for(api_url + "/openapi.json", api)
        wait_for(ui_url, ui)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=CHROME, headless=True, args=["--disable-web-security"]
            )
            context = browser.new_context(viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            page_errors: list[str] = []
            session_starts: list[str] = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on(
                "request",
                lambda request: (
                    session_starts.append(request.url)
                    if request.url.endswith("/api/projects/research-sessions/start")
                    else None
                ),
            )
            target = f"{ui_url}/project?path={quote(str(project_path), safe='')}"
            page.goto(target)
            row = page.locator(f'li[data-session-id="{session["id"]}"]')
            expect(row.locator(".session-status")).to_have_text("stopped")
            assert row.locator(".session-status i").evaluate(
                "element => element === element.parentElement.lastElementChild"
            )
            clarity = row.locator(".stopped-session-guidance")
            expect(clarity).to_contain_text("session was interrupted when its backend work stopped")
            expect(clarity).to_contain_text("Saved research is preserved.")
            expect(clarity).to_contain_text(
                "previously dispatched provider request may already have used allowance"
            )
            expect(clarity).to_contain_text("Resume when you are ready")
            expect(row.locator('button[title="Resume this session"]')).to_be_visible()
            expect(row.locator('button[title^="Stop Session"]')).to_have_count(0)
            expected_guidance = {
                2: "stopped by user",
                3: "required context exceeded the available context limit",
                4: "configured elapsed-time limit",
                5: "Configured cost limit reached; research remains paused.",
                6: "selected model or AI connection changed",
                7: "project or one of its strategies changed",
                8: "Review the stop details above",
            }
            for number, guidance in expected_guidance.items():
                variant = page.locator(".session-row").filter(has_text=f"Session #{number}")
                expect(variant.locator(".stopped-session-guidance")).to_contain_text(guidance)
            completed_protocol_row = page.locator(f'li[data-session-id="{completed_protocol_id}"]')
            incomplete_protocol_row = page.locator(
                f'li[data-session-id="{incomplete_protocol_id}"]'
            )
            expect(completed_protocol_row.locator(".session-status")).to_have_text("ended")
            expect(completed_protocol_row.locator(".session-progress-inline")).to_contain_text(
                "12/18 agent calls"
            )
            expect(
                completed_protocol_row.locator('button[title="Resume this session"]')
            ).to_have_count(0)
            expect(
                incomplete_protocol_row.locator('button[title="Resume this session"]')
            ).to_be_visible()
            completed_row = page.locator(f'li[data-session-id="{early_id}"]')
            interrupted_row = page.locator(f'li[data-session-id="{interrupted_id}"]')
            timed_row = page.locator(f'li[data-session-id="{timed_id}"]')
            completed_row.locator(".session-row-disclosure").click()
            completed_summary = completed_row.get_by_role(
                "complementary", name="Session status and next steps"
            )
            expect(completed_summary).to_contain_text("completed early after 7 of 30")
            expect(completed_summary).to_contain_text("bounded derivation was complete")
            expect(completed_summary).to_contain_text("turn count was an upper limit, not a target")
            expect(completed_row.locator('button[title="Resume this session"]')).to_have_count(0)
            interrupted_row.locator(".session-row-disclosure").click()
            interrupted_summary = interrupted_row.get_by_role(
                "complementary", name="Session status and next steps"
            )
            expect(interrupted_summary).to_contain_text("7 of 30 available turns")
            expect(interrupted_summary).to_contain_text("2 of 3")
            expect(interrupted_summary).to_contain_text("Provider response timed out")
            expect(interrupted_summary).to_contain_text(f"{saved_count} findings were preserved")
            expect(interrupted_summary).to_contain_text("Research is incomplete")
            expect(interrupted_row.locator(".session-progress-inline")).to_contain_text(
                "7/30 agent turns"
            )
            interrupted_row.get_by_role("button", name="Advanced Outcome").click()
            interrupted_row.get_by_text("Provenance", exact=True).click()
            expect(
                interrupted_row.locator(".outcome-provenance-group").filter(
                    has_text="Effective time ceiling"
                )
            ).to_contain_text("15 minutes (project setting: 60 minutes)")
            timed_row.locator(".session-row-disclosure").click()
            timed_summary = timed_row.get_by_role(
                "complementary", name="Session status and next steps"
            )
            expect(timed_summary).to_contain_text("effective time ceiling")
            expect(timed_summary).to_contain_text("15 minutes (project setting: 60 minutes)")
            expect(timed_summary).to_contain_text("2 findings were preserved")
            expect(timed_summary).to_contain_text("research is incomplete")
            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 844})
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            # Dismissing old status notices is a persisted presentation choice.
            # Both duplicate banners disappear; the session and Resume stay intact.
            row.locator(".session-row-disclosure").click()
            expect(row.locator(".stopped-session-guidance")).to_be_visible()
            expect(row.locator(".stopped-session-guidance .session-notice-title")).to_have_text(
                "Stopped"
            )
            expect(
                row.get_by_role("complementary", name="Session status and next steps")
            ).to_be_visible()
            expect(row.locator(".research-pause-guidance .session-notice-title")).to_have_text(
                "Stopped"
            )
            # Title and Dismiss share the same header line, rather than
            # reserving an empty action row above the explanation.
            for width in (1440, 390, 320):
                page.set_viewport_size({"width": width, "height": 844})
                for notice in (
                    row.locator(".stopped-session-guidance"),
                    row.get_by_role("complementary", name="Session status and next steps"),
                ):
                    layout = notice.evaluate("""element => {
                        const header = element.querySelector('.session-notice-header');
                        const title = header.querySelector('.session-notice-title').getBoundingClientRect();
                        const button = header.querySelector('.session-notice-dismiss').getBoundingClientRect();
                        const content = header.nextElementSibling.getBoundingClientRect();
                        return {
                            titleLeft: title.left, titleRight: title.right,
                            titleTop: title.top, titleBottom: title.bottom,
                            buttonLeft: button.left, buttonTop: button.top, buttonRight: button.right,
                            headerBottom: header.getBoundingClientRect().bottom,
                            contentTop: content.top,
                            noticeRight: element.getBoundingClientRect().right
                        };
                    }""")
                    assert layout["buttonLeft"] >= layout["titleRight"] - 1, layout
                    assert layout["buttonLeft"] - layout["titleRight"] <= 24, layout
                    assert abs(layout["titleTop"] - layout["buttonTop"]) <= 5, layout
                    assert layout["contentTop"] >= layout["headerBottom"] - 1, layout
                    assert layout["buttonRight"] <= layout["noticeRight"] + 1, layout
            row.locator(".stopped-session-guidance").get_by_role(
                "button", name="Dismiss notices for Session #1"
            ).click()
            expect(row.locator(".stopped-session-guidance")).to_have_count(0)
            expect(
                row.get_by_role("complementary", name="Session status and next steps")
            ).to_have_count(0)
            expect(row.locator(".session-status")).to_have_text("stopped")
            expect(row.locator('button[title="Resume this session"]')).to_be_visible()
            page.reload()
            row = page.locator(f'li[data-session-id="{session["id"]}"]')
            expect(row.locator(".stopped-session-guidance")).to_have_count(0)
            expect(row.locator(".session-status")).to_have_text("stopped")
            expect(row.locator('button[title="Resume this session"]')).to_be_visible()
            # Another historical session retains its own independent notices.
            other_row = page.locator(".session-row").filter(has_text="Session #2")
            expect(other_row.locator(".stopped-session-guidance")).to_be_visible()
            other_row.locator(".session-row-disclosure").click()
            other_row.get_by_role(
                "complementary", name="Session status and next steps"
            ).get_by_role("button", name="Dismiss notices for Session #2").click()
            expect(other_row.locator(".stopped-session-guidance")).to_have_count(0)
            expect(
                other_row.get_by_role("complementary", name="Session status and next steps")
            ).to_have_count(0)
            expect(other_row.locator(".session-status")).to_have_text("stopped")
            page.screenshot(path="/tmp/sigma-t95-paused-desktop.png", full_page=True)
            context.close()

            reopened = browser.new_context(viewport={"width": 390, "height": 844})
            page = reopened.new_page()
            page.route(
                "**/api/projects/research-sessions/*/control",
                lambda route: route.fulfill(
                    status=409,
                    content_type="application/json",
                    body=json.dumps(
                        {
                            "error": "AI connection changed; review it before resuming.\n\n**Action required**\n\n- Check the selected connection."
                        }
                    ),
                ),
            )
            # A fresh session may stop before any Investigator/Skeptic call.
            # The saved mandatory-compiler failure, not a Resume exception,
            # must own the same error toast and its reason-keyed dismissal.
            fresh = json.loads(json.dumps(session))
            fresh_id = str(uuid4())
            fresh_message = (
                "Required reference compilation interrupted: Gemini provider HTTP 404. "
                "Usage unknown; held allowance retained.\n\n**Provider response**\n\n"
                "- Original attempt not replayed.\n\n<script>window.__freshUnsafe = true</script>"
            )
            fresh.update(
                {
                    "id": fresh_id,
                    "session_number": 14,
                    "status": "stopped",
                    "current_action": "Stopped · required reference compilation",
                    "termination_reason_code": "provider_or_strategy_failure",
                    "message": fresh_message,
                    "artifacts": [],
                    "steps": [],
                    "strategy_runs": [],
                    "calls_used": 0,
                    "cycle": 0,
                }
            )
            fresh_file = sessions_path / f"{fresh_id}.json"
            fresh_file.write_text(json.dumps(fresh), encoding="utf-8")
            fresh_bytes = fresh_file.read_bytes()
            unexpected_dispatches = []
            page.on(
                "request",
                lambda request: (
                    unexpected_dispatches.append(request.url)
                    if request.method == "POST"
                    and (
                        request.url.endswith("/api/projects/research-sessions/start")
                        or request.url.endswith("/control")
                    )
                    else None
                ),
            )
            page.goto(target)
            fresh_row = page.locator(f'li[data-session-id="{fresh_id}"]')
            fresh_toast = page.locator(".request-toast-contextual").filter(has_text="HTTP 404")
            expect(fresh_row.locator(".session-status")).to_have_text("stopped")
            expect(fresh_toast).to_have_count(1)
            expect(fresh_toast).to_contain_text(re.compile(r"Session #?14\b"))
            expect(fresh_toast).to_contain_text("Usage unknown")
            expect(fresh_toast).to_contain_text("Do not retry or switch providers")
            expect(fresh_toast).not_to_contain_text("Check the specific funding denial")
            expect(
                fresh_toast.locator(".request-toast-markdown strong").filter(
                    has_text="Provider response"
                )
            ).to_have_count(1)
            expect(fresh_toast.locator(".request-toast-markdown li")).to_contain_text(
                "Original attempt not replayed."
            )
            expect(fresh_toast.locator("script")).to_have_count(0)
            assert page.evaluate("window.__freshUnsafe !== true")
            expect(fresh_row.locator(".stopped-session-guidance")).to_have_count(0)
            fresh_toast.get_by_role("button", name=re.compile("Dismiss notices")).click()
            expect(fresh_toast).to_have_count(0)
            page.reload()
            expect(fresh_row.locator(".session-status")).to_have_text("stopped")
            expect(fresh_toast).to_have_count(0)
            assert fresh_file.read_bytes() == fresh_bytes
            fresh["message"] = fresh_message + "\n\nDistinct recorded provider failure."
            fresh_file.write_text(json.dumps(fresh), encoding="utf-8")
            page.reload()
            expect(fresh_toast).to_contain_text("Distinct recorded provider failure")
            fresh_toast.get_by_role("button", name=re.compile("Dismiss notices")).click()
            expect(fresh_toast).to_have_count(0)
            # Registered compiler closure records have no HTTP status or
            # legacy outcome compilation object. Preserve their exact diagnostic.
            registered = json.loads(json.dumps(fresh))
            registered_id = str(uuid4())
            registered.update(
                {
                    "id": registered_id,
                    "session_number": 15,
                    "status": "paused",
                    "current_action": "Paused · reference compilation",
                    "message": (
                        "Reference compilation failed before guidance was accepted; "
                        "the cause is unverified. Original delivery or billing is not "
                        "proved settled. Do not retry or switch providers to replay "
                        "this attempt. Ask the administrator to reconcile the "
                        "original attempt and its held allowance."
                    ),
                }
            )
            registered["outcome"].pop("source_material", None)
            registered_file = sessions_path / f"{registered_id}.json"
            registered_file.write_text(json.dumps(registered), encoding="utf-8")
            registered_bytes = registered_file.read_bytes()
            denied = json.loads(json.dumps(registered))
            denied_id = str(uuid4())
            denied.update(
                {
                    "id": denied_id,
                    "session_number": 16,
                    "status": "stopped",
                    "current_action": "Stopped · funding reservation denied",
                    "message": "Provider-call funding reservation was denied.",
                }
            )
            (sessions_path / f"{denied_id}.json").write_text(
                json.dumps(denied), encoding="utf-8"
            )
            page.reload()
            registered_row = page.locator(f'li[data-session-id="{registered_id}"]')
            registered_toast = page.locator(".request-toast-contextual").filter(
                has_text="Reference compilation failed before guidance was accepted"
            )
            expect(registered_row.locator(".session-status")).to_have_text("stopped")
            expect(registered_toast).to_have_count(1)
            expect(registered_toast).to_contain_text(re.compile(r"Session #?15\b"))
            expect(registered_toast).to_contain_text("Original delivery or billing")
            expect(registered_toast).to_contain_text("Session log")
            expect(registered_toast).to_contain_text("Do not retry or switch providers")
            expect(registered_toast).not_to_contain_text("Check the specific funding denial")
            expect(registered_toast).not_to_contain_text("HTTP 404")
            expect(registered_row.locator(".stopped-session-guidance")).to_have_count(0)
            denied_row = page.locator(f'li[data-session-id="{denied_id}"]')
            expect(denied_row.locator(".stopped-session-guidance")).to_contain_text(
                "Check the specific funding denial above"
            )
            expect(
                page.locator(".request-toast-contextual").filter(
                    has_text=re.compile(r"Session #?16\b")
                )
            ).to_have_count(0)
            registered_toast.get_by_role("button", name=re.compile("Dismiss notices")).click()
            expect(registered_toast).to_have_count(0)
            page.reload()
            expect(registered_row.locator(".session-status")).to_have_text("stopped")
            expect(registered_toast).to_have_count(0)
            expect(registered_row.locator(".stopped-session-guidance")).to_have_count(0)
            assert registered_file.read_bytes() == registered_bytes
            assert not unexpected_dispatches, unexpected_dispatches

            row = page.locator(f'li[data-session-id="{session["id"]}"]')
            expect(row.locator(".session-status")).to_have_text("stopped")
            expect(row.locator(".stopped-session-guidance")).to_contain_text(
                "session was interrupted when its backend work stopped"
            )
            scroll_before_resume = page.evaluate("window.scrollY")
            page.locator('button[title="Resume this session"]').evaluate(
                "element => element.click()"
            )
            expect(page.get_by_role("alert")).to_be_visible(timeout=10000)
            toast = page.locator(".request-toast-contextual").filter(
                has_text="AI connection changed"
            )
            expect(toast).to_contain_text("AI connection changed")
            expect(toast.locator(".request-toast-markdown strong")).to_have_text("Action required")
            expect(toast.locator(".request-toast-markdown li")).to_have_text(
                "Check the selected connection."
            )
            expect(
                page.locator(".request-toast").filter(has_text="AI connection changed")
            ).to_have_count(1)
            expect(row.locator(".stopped-session-guidance")).to_have_count(0)
            toast.get_by_role("button", name=re.compile("Dismiss notices for Session")).click()
            expect(toast).to_have_count(0)
            page.locator('button[title="Resume this session"]').evaluate(
                "element => element.click()"
            )
            expect(toast).to_be_visible(timeout=10000)
            expect(row.locator(".session-status")).to_have_text("stopped")
            assert page.evaluate("window.scrollY") == scroll_before_resume
            parked_target = f"{ui_url}/project?path={quote(str(parked_path), safe='')}"
            page.goto(parked_target)
            parked_row = page.locator(f'li[data-session-id="{parked_id}"]')
            expect(parked_row.locator(".session-status")).to_have_text("stopped")
            expect(parked_row.locator(".session-progress-inline")).to_contain_text(
                "2/6 completed agent calls"
            )
            expect(parked_row.locator(".session-progress-inline")).to_contain_text(
                "1 findings recorded"
            )
            expect(parked_row.locator('button[title="Resume this session"]')).to_be_visible()
            parked_row.locator(".session-row-disclosure").click()
            parked_summary = parked_row.get_by_role(
                "complementary", name="Session status and next steps"
            )
            expect(parked_summary).to_contain_text("No runnable research direction remains")
            expect(parked_summary).to_contain_text("Saved findings are incomplete")
            expect(parked_summary).to_contain_text("changed evidence or targeted guidance")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert parked_record_path.read_bytes() == parked_bytes
            assert not session_starts, "Opening or viewing paused work must not start a session"
            assert not page_errors, page_errors
            page.screenshot(path="/tmp/sigma-t95-paused-mobile.png", full_page=True)
            browser.close()
    finally:
        ui.terminate()
        api.terminate()
        ui.wait(timeout=10)
        api.wait(timeout=10)

print(
    "T95 real Chrome stopped-session guidance, reload/reopen, guarded resume, and responsive checks passed"
)
