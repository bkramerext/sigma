"""Real Chrome stopped-session persistence and next-action guidance check."""

import os
from urllib.parse import quote

from playwright.sync_api import expect, sync_playwright

ui = os.environ.get("SIGMA_PAUSED_UI", "http://127.0.0.1:5195").rstrip("/")
fixture = os.environ.get("SIGMA_PAUSED_FIXTURE", "http://127.0.0.1:8025").rstrip("/")

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(
        executable_path=os.environ.get(
            "SIGMA_BROWSER_EXECUTABLE",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ),
        headless=True,
    )
    context = browser.new_context(viewport={"width": 1440, "height": 900})

    def new_page():
        page = context.new_page()

        def forward(route):
            route.fulfill(
                response=route.fetch(
                    url=route.request.url.replace(
                        ui.replace("http://", ""), fixture.replace("http://", "")
                    ),
                    headers={**route.request.headers, "origin": "http://127.0.0.1:5173"},
                )
            )

        page.route("**/api/**", forward)
        return page

    page = new_page()
    page.goto(ui + "/")
    welcome = page.locator("#invitation-welcome-dialog")
    if welcome.count() and welcome.is_visible():
        welcome.get_by_role("button", name="Let's get started", exact=True).click()
        expect(welcome).to_be_hidden()
    created = page.evaluate(
        "async () => { const response=await fetch('/api/projects/create',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:'Paused check '+crypto.randomUUID(),problem:'Inspect a bounded local research question.',investigation_type:'mathematical',difficulty:'easy'})}); return {status:response.status,body:await response.json()}; }"
    )
    assert created["status"] == 201, created
    path = created["body"]["path"]
    project_id = created["body"]["project"]["id"]
    strategy = page.evaluate(
        "async path => { const response=await fetch('/api/projects/strategies',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path,title:'Pause and stop fixture strategy',approach:'Inspect the saved objective and report one bounded observation.'})}); return {status:response.status,body:await response.json()}; }",
        path,
    )
    assert strategy["status"] == 201, strategy
    url = ui + "/project?path=" + quote(path, safe="")
    page.goto(url)
    page.wait_for_function(
        """async path => {
            const response = await fetch('/api/__fixture/browser-presence?' + new URLSearchParams({path}));
            return response.ok && (await response.json()).connected;
        }""",
        arg=path,
        timeout=20000,
    )
    heading = page.locator(".sessions-pane-heading")
    heading.get_by_role("button", name="New session", exact=True).click()
    heading.get_by_role("button", name="Start Session", exact=True).click()
    row = page.locator("li[data-session-id]").first
    expect(row.locator(".session-status")).to_have_text("running", timeout=15000)
    session_id = row.get_attribute("data-session-id")
    stopped = page.evaluate(
        "async ({id,path}) => { const response=await fetch(`/api/projects/research-sessions/${id}/control`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({path,action:'stop'})}); return {status:response.status,body:await response.json()}; }",
        {"id": session_id, "path": path},
    )
    assert stopped["status"] == 200 and stopped["body"]["status"] == "stopped", stopped
    page.close()
    page = new_page()
    page.goto(url)
    row = page.locator(f"li[data-session-id='{session_id}']")
    expect(row.locator(".session-status")).to_have_text("stopped", timeout=15000)
    guidance = row.get_by_role("note", name="Why session 1 stopped and what to do next")
    expect(guidance).to_contain_text("Stopped by user")
    expect(guidance).to_contain_text("Resume when you are ready")
    # The fixture deliberately delays each research role. On a heavily loaded
    # runner, however, Stop may arrive after a complete finding is persisted.
    # In either case the notice must agree with the actual durable stop receipt.
    complete_finding = any(
        artifact["investigator_output"] and artifact["skeptic_output"]
        for artifact in stopped["body"]["artifacts"]
    )
    incomplete_notice = (
        "The session is stopped and has not completed an Investigator/Skeptic finding. "
        "No answer to the project question is established yet."
    )
    if complete_finding:
        expect(guidance).not_to_contain_text(incomplete_notice)
    else:
        expect(guidance).to_contain_text(incomplete_notice)
    assert project_id == created["body"]["project"]["id"]

    # On the real Session page, Download is directly after Play and uses
    # exactly the same 28px hit target and button-to-button gap.
    page.goto(
        ui + "/session?session_log=" + quote(session_id, safe="") + "&path=" + quote(path, safe="")
    )
    toolbar = page.locator("#session-page-controls .session-heading-actions")
    play = toolbar.get_by_role("button", name="Resume Session 1")
    download = toolbar.get_by_role("link", name="Download session log")
    settings = toolbar.get_by_role("button", name="Session 1 settings")
    expect(play).to_be_visible(timeout=15000)
    expect(download).to_be_visible()
    expect(settings).to_be_visible()
    assert (
        download.evaluate("el => new URL(el.href).pathname")
        == f"/api/projects/research-sessions/{session_id}/log/download"
    )
    assert download.evaluate("el => new URL(el.href).searchParams.get('path')") == path
    assert toolbar.evaluate(
        """node => [...node.querySelectorAll('button, a')]
           .map(el => el.getAttribute('aria-label'))"""
    ) == ["Resume Session 1", "Download session log", "Session 1 settings"]
    boxes = toolbar.evaluate(
        """node => [...node.querySelectorAll('button, a')].map(el => {
            const r = el.getBoundingClientRect();
            return {left: r.left, right: r.right, top: r.top, height: r.height, width: r.width};
        })"""
    )
    assert all(abs(box["width"] - 28) < 1 and abs(box["height"] - 28) < 1 for box in boxes), boxes
    assert max(box["top"] for box in boxes) - min(box["top"] for box in boxes) < 1, boxes
    gaps = [boxes[i + 1]["left"] - boxes[i]["right"] for i in range(2)]
    assert abs(gaps[0] - gaps[1]) < 1 and all(gap >= 8 for gap in gaps), gaps
    hover_style = """el => {
        const style = getComputedStyle(el);
        return [style.backgroundColor, style.backgroundImage,
                style.borderColor, style.borderRadius];
    }"""
    # Shared workspace-icon-button styling transitions over 120ms. Compare
    # the real settled hover state, not two different animation frames.
    hover_states = []
    for control in (play, download, settings):
        control.hover()
        expect(control).to_have_css("border-top-color", "rgb(172, 112, 84)")
        hover_states.append(control.evaluate(hover_style))
    assert hover_states[0] == hover_states[1] == hover_states[2], hover_states
    with page.expect_download() as download_info:
        download.click()
    assert download_info.value.suggested_filename.endswith(".md")
    assert download_info.value.failure() is None

    page.goto(url)
    row = page.locator(f"li[data-session-id='{session_id}']")
    expect(row.locator(".session-status")).to_have_text("stopped", timeout=15000)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    row.get_by_role("button", name="Resume Session 1", exact=True).click()
    expect(row.locator(".session-status")).to_contain_text("running", timeout=15000)
    context.close()
    browser.close()

print(
    "PASS real Chrome stop/reopen/resume: clear guidance, Session download geometry and attachment, narrow layout."
)
