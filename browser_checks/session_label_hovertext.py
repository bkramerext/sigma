"""Real-browser label hover/focus checks on an isolated saved-session fixture."""

import json
import os
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

REPO = Path(__file__).resolve().parents[1]
ARCHIVE = (
    REPO
    / "docs/evaluations/fixtures/t17-8-answer-free/live-session-91e96112-27ce-412e-841f-5cbf67cbba75.json"
)


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def ready(url, process):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"Isolated server exited: {process.returncode}")
        try:
            with urlopen(url, timeout=1):
                return
        except OSError:
            time.sleep(0.1)
    raise AssertionError(f"Isolated server unavailable: {url}")


def check_hint(page, target, visible_text, explanation):
    expect(target).to_have_text(visible_text)
    assert target.get_attribute("title") is None
    target.hover()
    tooltip = page.get_by_role("tooltip")
    expect(tooltip).to_contain_text(explanation)
    expect(target).to_have_attribute("aria-describedby", "sigma-ui-tooltip")
    bounds = tooltip.bounding_box()
    assert bounds is not None
    width = page.viewport_size["width"]
    assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= width + 1, bounds
    if target.evaluate("element => element.matches('summary')"):
        # The label's direct text is narrow even when its disclosure fills
        # the entire row. Keep the wide hover target but anchor to the label.
        label = target.evaluate(
            """element => {
                const range = document.createRange();
                const text = [...element.childNodes].find(
                    node => node.nodeType === Node.TEXT_NODE && node.textContent.trim()
                );
                range.selectNodeContents(text);
                const rect = range.getBoundingClientRect();
                return {x: rect.x, width: rect.width};
            }"""
        )
        expected_x = max(
            8,
            min(width - bounds["width"] - 8, label["x"] + (label["width"] - bounds["width"]) / 2),
        )
        assert abs(bounds["x"] - expected_x) <= 2, (bounds, label, expected_x)
    page.mouse.move(0, 0)
    target.evaluate("element => element.blur()")
    expect(tooltip).to_have_count(0)
    # Use actual sequential keyboard navigation, not programmatic target.focus().
    for _ in range(500):
        page.keyboard.press("Tab")
        if target.evaluate("element => document.activeElement === element"):
            break
    expect(target).to_be_focused()
    assert target.evaluate("element => element.matches(':focus-visible')")
    expect(tooltip).to_contain_text(explanation)
    expect(target).to_have_attribute("aria-describedby", "sigma-ui-tooltip")
    target.evaluate("element => element.blur()")
    expect(tooltip).to_have_count(0)
    expect(target).to_have_text(visible_text)


with tempfile.TemporaryDirectory(prefix="sigma-session-hovertext-") as temporary:
    root = Path(temporary)
    project_path = root / "hovertext.sigma"
    archived = json.loads(ARCHIVE.read_text(encoding="utf-8"))
    session = archived["research_sessions"][0]
    # Deliberately synthetic projection state in a copy, never in saved user history.
    for artifact in session["artifacts"]:
        artifact.setdefault("objective_review", {})["status"] = "partial"
        artifact["objective_review"]["verification_status"] = "incomplete"
    session["status"] = "paused"
    session["message"] = "Paused by user."
    session["project_path"] = str(project_path)
    sessions_path = project_path / "research-sessions"
    sessions_path.mkdir(parents=True)
    (project_path / "project.json").write_text(json.dumps(archived["project"]), encoding="utf-8")
    (sessions_path / f"{session['id']}.json").write_text(json.dumps(session), encoding="utf-8")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("SIGMA_", "OPENAI_", "ANTHROPIC_"))
    }
    env["SIGMA_PROJECTS_ROOT"] = str(root)
    for key, name in (
        ("SIGMA_STATE_DIR", "state"),
        ("SIGMA_AUTH_HOME", "auth"),
        ("SIGMA_CLOUD_AUTH_HOME", "cloud"),
    ):
        directory = root / name
        directory.mkdir(mode=0o700)
        env[key] = str(directory)
    api_port, ui_port = free_port(), free_port()
    while api_port == ui_port:
        ui_port = free_port()
    api_url = f"http://127.0.0.1:{api_port}"
    ui_url = f"http://127.0.0.1:{ui_port}"
    api = subprocess.Popen(
        [
            "uv",
            "run",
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
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    env["SIGMA_API_TARGET"] = api_url
    ui = subprocess.Popen(
        [
            "npm",
            "--prefix",
            "frontend",
            "run",
            "dev",
            "--",
            "--host",
            "127.0.0.1",
            "--port",
            str(ui_port),
            "--strictPort",
        ],
        cwd=REPO,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ready(api_url + "/openapi.json", api)
        ready(ui_url, ui)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                executable_path=os.environ.get(
                    "SIGMA_BROWSER_EXECUTABLE",
                    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                ),
                headless=True,
            )
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            provider_requests = []
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))

            def guard(route):
                request = route.request
                target = urlsplit(request.url)
                if target.scheme in {"http", "https"} and target.hostname != "127.0.0.1":
                    provider_requests.append(request.url)
                    route.abort()
                    return
                if request.method not in {"GET", "HEAD", "OPTIONS"} and (
                    target.path.startswith("/api/projects/research-sessions/")
                    or target.path.startswith("/api/projects/text/convert")
                    or target.path.startswith("/api/projects/proposals/generate")
                    or target.path.startswith("/api/projects/papers/")
                    or target.path.startswith("/api/projects/source-material/")
                ):
                    provider_requests.append(request.url)
                    route.abort()
                    return
                if target.path == "/api/projects/research-presence":
                    # This fixture does not exercise browser presence. Do not
                    # buffer an indefinitely open SSE using route.fetch().
                    route.fulfill(status=204)
                    return
                if request.url.startswith(ui_url + "/api/"):
                    # Match the existing combined disclosure fixture: forward only
                    # local API requests using the trusted development origin.
                    route.fulfill(
                        response=route.fetch(
                            url=request.url.replace(ui_url, api_url, 1),
                            headers={**request.headers, "origin": "http://127.0.0.1:5173"},
                        )
                    )
                else:
                    route.continue_()

            page.route("**/*", guard)
            page.goto(f"{ui_url}/project?path={quote(str(project_path), safe='')}")
            row = page.locator(f'li[data-session-id="{session["id"]}"]')
            expect(row).to_be_visible(timeout=20000)
            understanding = page.locator(".current-understanding")
            expect(understanding).to_be_visible()
            header = understanding.locator(":scope > summary > span").first
            check_hint(page, header, "Current understanding", "not independent verification")
            if understanding.get_attribute("open") is None:
                header.click()
            qualifier = (
                understanding.locator("p.hint")
                .filter(has_text="partial reported · Incomplete")
                .first
            )
            expect(qualifier).to_have_text("partial reported · Incomplete")
            check_hint(
                page,
                qualifier.get_by_text("partial reported", exact=True),
                "partial reported",
                "not a complete solution",
            )
            check_hint(
                page,
                qualifier.get_by_text("Incomplete", exact=True),
                "Incomplete",
                "evidence or checks are still missing",
            )
            disclosure = row.locator(".session-row-disclosure")
            if disclosure.get_attribute("aria-expanded") != "true":
                disclosure.click()
            outcome = row.locator(".session-outcome")
            check_hint(
                page,
                outcome.locator(".outcome-confidence strong").first,
                "Verification:",
                "not independent proof",
            )
            standards = outcome.locator(".outcome-source-material > summary")
            check_hint(page, standards, "Research Standards", "not independent evidence")
            was_open = standards.evaluate("element => element.parentElement.open")
            standards.press("Enter")
            assert standards.evaluate("element => element.parentElement.open") != was_open
            hint = outcome.locator(".advanced-outcome-hint")
            if hint.is_visible():
                hint.get_by_role("button", name="Advanced Outcome").click()
            advanced = outcome.locator(".outcome-advanced")
            expect(advanced).to_be_visible()
            expect(advanced.locator(".outcome-other-details")).to_have_count(0)
            conclusion = advanced.locator(".outcome-conclusion > summary")
            check_hint(page, conclusion, "Conclusions so far", "saved session conclusion")
            provenance = advanced.locator(":scope > details > summary").filter(
                has_text=re.compile(r"^Provenance$")
            )
            check_hint(page, provenance, "Provenance", "Where saved findings")
            provenance.click()
            configuration = advanced.locator("summary").filter(has_text="Session and configuration")
            expect(configuration.locator("..")).not_to_have_attribute("open", "")
            configuration.click()
            check_hint(
                page,
                advanced.get_by_text("Model and thinking", exact=True),
                "Model and thinking",
                "not a receipt from the provider",
            )
            provenance.click()
            row.locator(".session-settings-action").click()
            dialog = page.get_by_role("dialog", name="Session Settings")
            expect(dialog).to_be_visible()
            check_hint(
                page, dialog.get_by_text("Turns", exact=True), "Turns", "Maximum research turns"
            )
            check_hint(
                page,
                dialog.get_by_text("Supervisor steering level", exact=True).first,
                "Supervisor steering level",
                "does not direct the research",
            )
            expect(dialog.locator(".session-settings-supervisor-help")).to_contain_text(
                "Medium offers earlier, evidence-qualified nudges"
            )
            selector = dialog.get_by_role("combobox", name="Supervisor steering level")
            selector.click()
            expect(dialog.get_by_role("option", name="None", exact=True)).to_be_visible()
            expect(dialog.get_by_role("option", name="Light", exact=True)).to_be_visible()
            expect(dialog.get_by_role("option", name="Medium", exact=True)).to_be_visible()
            expect(dialog.get_by_role("option", name="Heavy", exact=True)).to_be_visible()
            page.keyboard.press("Escape")
            dialog.get_by_role("button", name="Close Session Settings").click()
            expect(dialog).to_have_count(0)
            page.set_viewport_size({"width": 390, "height": 844})
            check_hint(
                page,
                qualifier.get_by_text("Incomplete", exact=True),
                "Incomplete",
                "evidence or checks are still missing",
            )
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.set_viewport_size({"width": 1440, "height": 1000})
            row.locator(".session-log-open-link").click()
            transcript = page.locator(".session-transcript-turn-heading > span").first
            expect(transcript).to_be_visible(timeout=20000)
            check_hint(page, transcript, transcript.inner_text(), "grouping by research turn")
            # Exercise the real transcript rendering with a provider-free polling fixture.
            snapshot = {
                "events": [],
                "cursor": 0,
                "short_name": "Parallel agents",
                "project_title": "Parallel agents",
                "session": {"number": 1, "status": "running"},
                "transcript_state_version": "1",
                "transcript_state": [
                    {
                        "step_id": "active-a",
                        "role": "investigator",
                        "round": 3,
                        "strategy_id": "a",
                        "status": "running",
                    },
                    {
                        "step_id": "active-b",
                        "role": "skeptic",
                        "round": 2,
                        "strategy_id": "b",
                        "status": "running",
                    },
                    {
                        "step_id": "active-c",
                        "role": "investigator",
                        "round": 3,
                        "strategy_id": "c",
                        "status": "running",
                    },
                    {
                        "step_id": "complete-b",
                        "role": "investigator",
                        "round": 2,
                        "strategy_id": "b",
                        "status": "completed",
                    },
                ],
            }
            page.route(
                re.compile(r"/api/projects/research-sessions/[^/]+/log\?"),
                lambda route: route.fulfill(json=snapshot),
            )
            page.reload()
            heartbeat = ".session-transcript-current-turn"
            dots = page.locator(f".session-transcript-entry-heading {heartbeat}")
            expect(dots).to_have_count(3, timeout=20000)
            for step_id in ("active-a", "active-b", "active-c"):
                entry = page.locator(f'[data-transcript-entry="saved-{step_id}"]')
                expect(entry.locator(heartbeat)).to_be_visible()
            expect(
                page.locator('[data-transcript-entry="saved-complete-b"]').locator(heartbeat)
            ).to_have_count(0)
            expect(page.locator(f".session-transcript-turn-heading {heartbeat}")).to_have_count(0)
            snapshot["transcript_state"][0]["status"] = "completed"
            snapshot["transcript_state_version"] = "2"
            expect(dots).to_have_count(2, timeout=10000)
            snapshot["session"]["status"] = "paused"
            expect(dots).to_have_count(0, timeout=10000)
            # Exercise the live-settings UI contract with held HTTP acknowledgements.
            # The historical archive is read-only; synthesize a running v2 projection
            # at the browser boundary, with no provider calls or real session mutation.
            saved_settings = {
                "name": "",
                "supervisor_mode": "light",
                "unlimited_turns": False,
                "brainstorm_mode": False,
                "turn_limit": 4,
            }
            writes = []
            pending = []
            projection = {"status": "running", "revision": 0, "read_error": False}
            public_session = {}

            def wait_for_write():
                deadline = time.monotonic() + 5
                while not pending and time.monotonic() < deadline:
                    page.wait_for_timeout(25)
                assert len(pending) == 1, writes

            def settings_route(route):
                writes.append(route.request.post_data_json["settings"])
                pending.append(route)

            def projected_session(value):
                return {
                    **value,
                    "status": projection["status"],
                    "scheduler_version": 2,
                    "cycle_limit": saved_settings["turn_limit"],
                    "session_settings": dict(saved_settings),
                    "project_id": archived["project"]["id"],
                    "updated_at": f"2099-01-01T00:00:0{projection['revision']}+00:00",
                    "explicit_resume_turn_available": projection["status"] == "paused",
                }

            def sessions_route(route):
                if projection["read_error"] and "/research-sessions/" in route.request.url:
                    route.fulfill(status=404, json={"error": "Fixture session missing"})
                    return
                response = route.fetch(
                    url=route.request.url.replace(ui_url, api_url, 1),
                    headers={**route.request.headers, "origin": "http://127.0.0.1:5173"},
                )
                body = response.json()
                if "sessions" in body:
                    for item in body["sessions"]:
                        if item["id"] == session["id"]:
                            public_session.update(item)
                    body["sessions"] = [projected_session(item) for item in body["sessions"]]
                else:
                    public_session.update(body)
                    body = projected_session(body)
                route.fulfill(json=body)

            settings_pattern = re.compile(r"/api/projects/research-sessions/[^/]+/settings$")
            session_pattern = re.compile(r"/api/projects/research-sessions(?:/[^/?]+)?\?path=")
            page.route(settings_pattern, settings_route)
            page.route(session_pattern, sessions_route)
            page.goto(f"{ui_url}/project?path={quote(str(project_path), safe='')}")
            expect(row.locator(".session-status")).to_have_text("running", timeout=20000)
            row.locator(".session-settings-action").click()
            expect(dialog.locator("#session-settings-turns")).to_have_value("4")
            dialog.locator("#session-settings-turns").fill("8")
            dialog.get_by_role("button", name="Close Session Settings").click()
            expect(dialog).to_have_count(0, timeout=1000)
            saving = row.get_by_role("status").filter(has_text="Saving session settings")
            expect(saving).to_be_visible()
            wait_for_write()
            row.locator(".session-settings-action").click()
            expect(dialog.locator("#session-settings-turns")).to_have_value("8")
            dialog.locator("#session-settings-turns").fill("9")
            dialog.get_by_role("button", name="Close Session Settings").click()
            expect(dialog).to_have_count(0, timeout=1000)
            # The original write must not overwrite the newer pending edit.
            assert len(pending) == 1 and writes[0]["turn_limit"] == 8, writes
            saved_settings.update(writes[0])
            projection["revision"] += 1
            pending.pop(0).fulfill(json=projected_session(public_session))
            expect(saving).to_be_visible()
            wait_for_write()
            assert writes[-1]["turn_limit"] == 9, writes
            pending.pop(0).fulfill(status=400, json={"error": "Fixture settings rejected"})
            failure = row.get_by_role("alert").filter(has_text="Fixture settings rejected")
            expect(failure).to_be_visible()
            row.locator(".session-settings-action").click()
            expect(dialog.locator("#session-settings-turns")).to_have_value("9")
            dialog.get_by_role("button", name="Close Session Settings").click()
            expect(dialog).to_have_count(0)
            failure.get_by_role("button", name="Retry", exact=True).click()
            expect(saving).to_be_visible()
            wait_for_write()
            assert writes[-1]["turn_limit"] == 9, writes
            saved_settings.update(writes[-1])
            projection["revision"] += 1
            pending.pop(0).fulfill(json=projected_session(public_session))
            expect(saving).to_have_count(0)
            expect(failure).to_have_count(0)
            row.locator(".session-settings-action").click()
            expect(dialog.locator("#session-settings-turns")).to_have_value("9")
            dialog.get_by_role("button", name="Close Session Settings").click()
            expect(dialog).to_have_count(0)
            assert [item["turn_limit"] for item in writes] == [8, 9, 9], writes
            # A newer worker snapshot followed by an older polling response
            # cannot regress the displayed ceiling, even after acknowledgement.
            progress = row.locator(".session-progress-inline").filter(has_text="Turn")
            saved_settings["turn_limit"] = 11
            projection["revision"] += 1
            expect(progress).to_contain_text("of 11", timeout=10000)
            saved_settings["turn_limit"] = 9
            projection["revision"] -= 1
            with page.expect_response(
                lambda response: (
                    "/research-sessions/" in response.url
                    and "?path=" in response.url
                    and response.request.method == "GET"
                )
            ):
                pass
            expect(progress).to_contain_text("of 11")
            projection["revision"] += 2
            # Paused sessions must not Resume with a pending or rejected edit.
            projection["status"] = "paused"
            projection["revision"] += 1
            page.reload()
            expect(row.locator(".session-status")).to_have_text("stopped", timeout=20000)
            resume = row.get_by_role("button", name="Resume Session 1", exact=True)
            expect(resume).to_be_enabled()
            row.locator(".session-settings-action").click()
            dialog.locator("#session-settings-turns").fill("10")
            # Let the autosave start, then close. It must not be duplicated.
            wait_for_write()
            dialog.get_by_role("button", name="Close Session Settings").click()
            expect(dialog).to_have_count(0, timeout=1000)
            expect(resume).to_be_disabled()
            pending.pop(0).fulfill(status=400, json={"error": "Fixture settings rejected"})
            expect(failure).to_be_visible()
            expect(resume).to_be_disabled()
            discard = failure.get_by_role("button", name="Use saved settings", exact=True)
            projection["read_error"] = True
            discard.click()
            missing = row.get_by_role("alert").filter(has_text="Fixture session missing")
            expect(missing).to_be_visible()
            expect(resume).to_be_disabled()
            projection["read_error"] = False
            # A failed acknowledgement may have committed; explicit discard
            # must reconcile the actual accepted values, not an earlier draft.
            saved_settings.update(writes[-1])
            projection["revision"] += 1
            missing.get_by_role("button", name="Use saved settings", exact=True).click()
            expect(missing).to_have_count(0)
            expect(resume).to_be_enabled()
            row.locator(".session-settings-action").click()
            expect(dialog.locator("#session-settings-turns")).to_have_value("10")
            dialog.get_by_role("button", name="Close Session Settings").click()
            expect(dialog).to_have_count(0)
            assert [item["turn_limit"] for item in writes] == [8, 9, 9, 10], writes
            # Leaving the workspace while a write is held must not issue the
            # next queued write from the disposed component.
            row.locator(".session-settings-action").click()
            dialog.locator("#session-settings-turns").fill("12")
            dialog.get_by_role("button", name="Close Session Settings").click()
            wait_for_write()
            row.locator(".session-settings-action").click()
            dialog.locator("#session-settings-turns").fill("13")
            dialog.get_by_role("button", name="Close Session Settings").click()
            page.get_by_role("link", name="Go back to home page").click()
            expect(page.get_by_role("heading", name="Projects", exact=True)).to_be_visible()
            saved_settings.update(writes[-1])
            projection["revision"] += 1
            pending.pop(0).fulfill(json=projected_session(public_session))
            expect(
                page.get_by_text("A queued Session Settings edit was not sent", exact=False)
            ).to_be_visible()
            assert [item["turn_limit"] for item in writes] == [8, 9, 9, 10, 12], writes
            page.unroute(settings_pattern, settings_route)
            page.unroute(session_pattern, sessions_route)
            assert not provider_requests, provider_requests
            assert not errors, errors
            print("Session label hover/focus acceptance passed (desktop, mobile, transcript).")
            browser.close()
    finally:
        for process in (ui, api):
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
