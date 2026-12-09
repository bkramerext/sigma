"""Real Chrome checks for saved session Conclusions at desktop and phone widths."""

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

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect, sync_playwright
from research_economics import check_economics, install_economics_fixture

REPO = Path(__file__).resolve().parents[1]
SCREENSHOT_DIR = Path(os.environ.get("SIGMA_OUTCOME_SCREENSHOT_DIR", "/tmp"))
SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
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


def wait_for(url: str, process: subprocess.Popen, timeout: float = 30) -> None:
    import urllib.error
    import urllib.request

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"Isolated server exited with status {process.returncode}")
        try:
            with urllib.request.urlopen(url, timeout=1):
                return
        except (OSError, urllib.error.URLError):
            time.sleep(0.1)
    raise AssertionError(f"Isolated server did not become ready: {url}")


with tempfile.TemporaryDirectory(prefix="sigma-t47-browser-") as temporary:
    root = Path(temporary)
    project_path = root / "conclusions.sigma"
    archived = json.loads(ARCHIVE.read_text(encoding="utf-8"))
    project = archived["project"]
    session = archived["research_sessions"][0]
    # Reuse an archived record to exercise the pause explanation without
    # starting or fabricating provider work.
    session["status"] = "paused"
    session["message"] = (
        "Paused by user. A dispatched provider request may still consume allowance."
    )
    sessions_path = project_path / "research-sessions"
    sessions_path.mkdir(parents=True)
    (project_path / "project.json").write_text(json.dumps(project), encoding="utf-8")
    session["project_path"] = str(project_path.resolve())
    session["outcome"]["conclusion"] = (
        "### Preliminary finding\n\n"
        "For the meromorphic continuation ζ(s)=s/(s−1)−s∫_1^∞{x}^{−s−1} dx on Re(s)>0, "
        "ζ(σ+it)≠0 whenever T=|t|≥1 and σ≥1−1/[256(4T+9)^4(2T+4)]. "
        "This does not prove or disprove the Riemann Hypothesis.\n\n"
        "The investigation is paused; this is not a completed conclusion.\n\n"
        "The Euler-product logarithm and 3+4cosθ+cos(2θ)≥0 imply ζ(1+it)^3|ζ(1+2it)|≥1. "
        "A zero at β+it with β≥1−ε would imply |ζ(1+it)|≤2rM(T), "
        "where M(T)=4T+9. Choosing ε=1/[256(4T+9)^4(2T+4)] forces the product to be at most 1/2."
    )
    session["outcome"]["conclusion"] += (
        "\n\nA model_output label remains ordinary prose, while a_n is indexed notation.\n\n"
        + (
            "Display fixture only: this saved notation is used to check presentation, not to claim a verified result. "
            * 12
        )
    )
    # Exact AI Agents proof excerpt reproducing fused commands and bad fractions.
    session["outcome"]["conclusion"] += (
        "\n\n"
        "Let X_hi=(1/r_h)Σ_j(S_Ahij−S_Bhij), so X_hi∈[−1,1], and D=Σ_h(w_h/n_h)Σ_i "
        "X_hi. Under independent clusters, E[D]=d. A centered variable supported on an "
        "interval of length 2 has moment-generating function at most exp(λ²/2). "
        "Applying this bound to the weighted independent X_hi gives "
        "E[exp(λ(D−d))]≤exp(λ²V/2), where V=Σ_h w_h²/n_h. Markov's inequality and "
        "minimization at λ=t/V give Pr(D−d≥t)≤exp(−t²/(2V)). Taking t=sqrt(2V log(1/α)) "
        "shows d≥D−t with probability at least 1−α. Repetition count r_h does not enter "
        "the worst-case radius: perfectly correlated repeats cannot create additional "
        "independent tasks."
        "\n\n"
        "**Skeptic review:** accepted — Each cluster average has range length two. The "
        "centered bounded-variable inequality therefore contributes exp(λ²a_hi²/2) for "
        "weight a_hi=w_h/n_h. Independence across complete clusters gives Σ_hi "
        "a_hi²=Σ_h w_h²/n_h and the stated one-sided tail radius. No independence among "
        "repeated runs is required."
    )
    session["outcome"]["solution_review"] = {
        "status": "achieved",
        "claim": "Conditional on general position, R(n) = 1 + n(n+1)/2.",
        "claim_scope": "conditional",
        "argument_summary": "The insertion bound and attaining construction match under the premise.",
        "assumptions": ["The lines are in general position."],
        "proof_obligations": [],
        "open_obligations": [],
        "argument_steps": [
            {
                "number": 1,
                "title": "Bound the pieces made by the new line",
                "argument": "At most n−1 crossings divide the new line into at most n pieces.",
                "epistemic_status": "deduction",
                "basis_artifact_ids": [],
                "research_artifact_id": session["artifacts"][0]["id"],
                "review": {
                    "disposition": "accepted",
                    "rationale": "The intersection bound yields at most n pieces.",
                    "objection": "",
                    "basis_artifact_ids": [],
                },
            }
        ],
        "strategy_findings": [],
        "skeptic_response": "The local insertion inference is sound under the stated premise.",
        "skeptic_objections": [],
        "unresolved_objections": [],
        "resolved_objections": [],
        "basis_artifact_ids": [],
    }
    latest_artifact = session["artifacts"][-1]
    latest_artifact["reasoning_steps"] = session["outcome"]["solution_review"]["argument_steps"]
    latest_artifact["objective_review"] = {
        key: value
        for key, value in session["outcome"]["solution_review"].items()
        if key
        in {
            "status",
            "claim",
            "claim_scope",
            "argument_summary",
            "assumptions",
            "proof_obligations",
            "open_obligations",
            "unresolved_objections",
            "resolved_objections",
            "basis_artifact_ids",
            "argument_steps",
        }
    }
    session["outcome_conclusion_version"] = 1
    # Realistic saved provider-input payload, never needed for the initial
    # browser render even if the session details are open.
    if session.get("steps"):
        session["steps"][0]["provider_input_audit"] = {
            "kind": "provider_input",
            "status": "saved",
            "headers_included": False,
            "request_body": {
                "instructions": "Offline acceptance fixture",
                "input": "long-input-" * 12000,
            },
        }
    (sessions_path / f"{session['id']}.json").write_text(
        json.dumps(session, ensure_ascii=False), encoding="utf-8"
    )
    sessions = [session]

    api_port, ui_port = free_port(), free_port()
    while ui_port == api_port:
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
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=ui_url)
            errors: list[str] = []
            starts: list[str] = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on(
                "request",
                lambda request: (
                    starts.append(request.url)
                    if request.url.endswith("/api/projects/research-sessions/start")
                    else None
                ),
            )
            pending_text_routes: list[object] = []

            def mock_conversion_settings(route):
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps({"available": True, "binding": "fixture-binding"}),
                )

            def queue_text_conversion(route):
                pending_text_routes.append(route)

            page.route("**/api/projects/proposals/config**", mock_conversion_settings)
            page.route("**/api/projects/text/convert", queue_text_conversion)
            install_economics_fixture(page, session["id"])
            page.goto(f"{ui_url}/project?path={quote(str(project_path), safe='')}")
            # Schema-v13 project descriptions render Markdown directly. The
            # legacy project-level plain/Markdown conversion controls were
            # removed; retain browser coverage for the new subject/outcome/
            # publication display and the existing strategy conversion UI.
            project_toggle = page.locator(
                '#project-pane-heading button[aria-controls="project-pane-content"]'
            )
            expect(project_toggle).to_be_visible(timeout=20000)
            if project_toggle.get_attribute("aria-expanded") == "false":
                project_toggle.click()
            subject = page.locator(".sigma-description-field").filter(
                has=page.get_by_role("heading", name="Research Problem", exact=True)
            )
            expect(subject.get_by_role("heading", name="Research Problem")).to_be_visible(
                timeout=20000
            )
            expect(subject.locator(".sigma-description-rendered")).to_contain_text(
                project["problem"]
            )
            expect(page.get_by_role("heading", name="Desired Outcomes")).to_be_visible()
            expect(page.get_by_role("heading", name="Paper Requirements")).to_be_visible()
            expect(page.locator("#project-markdown-slot .sigma-render-toggle")).to_have_count(0)
            page.locator(".project-pane-title-line").screenshot(
                path="/tmp/sigma-copy-buttons-desktop.png"
            )
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            expect(subject).to_be_visible()
            page.screenshot(path="/tmp/sigma-project-markdown-formatting-mobile.png")
            page.locator(".project-pane-title-line").screenshot(
                path="/tmp/sigma-copy-buttons-mobile.png"
            )
            page.set_viewport_size({"width": 1440, "height": 1000})
            strategy_markdown = page.locator(".strategy-markdown-slot .sigma-render-toggle").first
            expect(strategy_markdown).to_be_visible()
            strategy_copy = page.locator(".strategy-copy-slot .text-copy-button").first
            expect(strategy_copy).to_be_enabled()
            strategy_copy.click()
            expect(strategy_copy).to_have_accessible_name("Copied strategy approach to clipboard")
            assert (
                page.evaluate("navigator.clipboard.readText()")
                == project["strategies"][0]["approach"]
            )
            strategy_copy.click()
            assert (
                page.evaluate("navigator.clipboard.readText()")
                == project["strategies"][0]["approach"]
            )
            strategy_markdown.click()
            strategy_status = page.locator(".strategy-markdown-slot .text-view-format-status").first
            expect(strategy_status).to_be_visible()
            assert (
                strategy_status.evaluate("element => getComputedStyle(element.parentElement).gap")
                == "3px"
            )
            strategy_hourglass = page.locator(
                ".strategy-markdown-slot .sigma-unified-hourglass"
            ).first
            expect(strategy_hourglass).to_be_visible()
            assert (
                strategy_hourglass.evaluate("element => getComputedStyle(element).pointerEvents")
                == "none"
            )
            assert strategy_hourglass.get_attribute("data-tooltip") is None
            expect(
                page.locator(".strategy-markdown-slot button.sigma-unified-markdown")
            ).to_have_count(0)
            page.locator(".strategy-title-line").first.screenshot(
                path="/tmp/sigma-strategy-markdown-formatting.png"
            )
            pending_text_routes.pop(0).fulfill(
                status=503,
                content_type="application/json",
                body='{"error":"Mock provider unavailable"}',
            )
            papers_pane = page.locator(".papers-pane")
            expect(papers_pane.get_by_role("heading", name="Papers")).to_be_visible()
            expect(papers_pane.get_by_role("button", name="New paper", exact=True)).to_be_visible()
            expect(papers_pane.locator(".section-count")).to_have_text("0 papers, 0 running")
            expect(papers_pane.get_by_role("button", name="Include in paper")).to_have_count(0)
            papers_pane.get_by_role("button", name="New paper", exact=True).click()
            expect(papers_pane.get_by_role("button", name="Start Paper")).to_be_visible()
            settings = papers_pane.get_by_role("button", name="Paper settings", exact=True)
            expect(settings).to_be_enabled()
            settings.click()
            options = page.get_by_role("dialog", name="Paper Settings", exact=True)
            expect(options.get_by_role("combobox", name="Publication style")).to_be_visible()
            expect(options.get_by_role("combobox", name="Editorial attention")).to_be_enabled()
            expect(
                options.get_by_text(
                    "Paper generation can be restarted from various steps.", exact=True
                )
            ).to_be_visible()
            expect(options.locator("#paper-publication-style-help")).to_have_text(
                "Academic uses conventional TeX presentation."
            )
            geometry = options.evaluate(
                """el => {
                    const r = el.getBoundingClientRect();
                    return {x: r.x, y: r.y, width: r.width, height: r.height,
                        viewportWidth: innerWidth, viewportHeight: innerHeight};
                }"""
            )
            assert abs(geometry["x"] + geometry["width"] / 2 - geometry["viewportWidth"] / 2) < 2, (
                geometry
            )
            assert (
                abs(geometry["y"] + geometry["height"] / 2 - geometry["viewportHeight"] / 2) < 2
            ), geometry
            assert abs(geometry["width"] - min(560, geometry["viewportWidth"] - 32)) < 2, geometry
            assert options.evaluate("el => el.contains(document.activeElement)")
            page.keyboard.press("Escape")
            expect(options).to_have_count(0)
            expect(settings).to_be_focused()
            papers_pane.get_by_role("button", name="Cancel", exact=True).click()
            expect(settings).to_have_count(0)
            expect(papers_pane.get_by_role("button", name="New paper", exact=True)).to_be_visible()
            papers_pane.get_by_role("button", name="New paper", exact=True).click()
            page.route(
                "**/api/projects/papers/preflight?**",
                lambda route: route.fulfill(
                    status=409,
                    content_type="application/json",
                    body='{"error":"No AI connection is available for paper generation."}',
                ),
            )
            papers_pane.get_by_role("button", name="Start Paper").click()
            # The isolated fixture lacks provider credentials; a rejected dispatch
            # must not invent a numbered active paper.
            expect(papers_pane.get_by_role("button", name="Stop paper generation")).to_have_count(0)
            page.unroute("**/api/projects/papers/preflight?**")
            expect(papers_pane.get_by_role("button", name="Generate paper")).to_be_visible()
            # No provider is connected in this offline fixture. The attempted
            # generation must fail safely without fabricating a numbered draft.
            expect(papers_pane.get_by_role("button", name="New paper", exact=True)).to_be_visible()
            expect(papers_pane.get_by_role("button", name="New paper", exact=True)).to_be_enabled(
                timeout=10000
            )
            expect(papers_pane.locator(".section-count")).to_have_text("1 paper, 0 running")
            expect(
                papers_pane.get_by_role("button", name="Start over on paper generation")
            ).to_have_count(0)
            assert papers_pane.locator(".paper-draft-card .saved-paper-title-tools").evaluate(
                """el => {
                    const play = el.querySelector(".paper-draft-process-control");
                    const settings = el.querySelector(".session-settings-action");
                    return play && settings && Boolean(play.compareDocumentPosition(settings) & 4);
                }"""
            )
            expect(
                papers_pane.get_by_role("button", name="Remove unfinished Paper 1")
            ).to_have_count(0)
            expect(page.locator(".sessions-pane-heading .section-count")).to_contain_text(
                "1 session", timeout=15000
            )
            # The simplified Outcome hint directly enables the saved project preference.
            first_row = page.locator(f'li[data-session-id="{session["id"]}"]')
            paper_tools = papers_pane.locator(".paper-draft-card .saved-paper-title-tools")
            session_tools = first_row.locator(".session-heading-actions")
            for prop in ("column-gap", "row-gap"):
                expect(paper_tools).to_have_css(
                    prop,
                    session_tools.evaluate(
                        "(el, prop) => getComputedStyle(el).getPropertyValue(prop)", prop
                    ),
                )
            paper_line = papers_pane.locator(".paper-draft-card .saved-paper-title-first-line")
            session_line = first_row.locator(".session-title-line")
            expect(paper_line).to_have_css(
                "column-gap",
                session_line.evaluate("el => getComputedStyle(el).columnGap"),
            )
            for wrapper in paper_tools.locator(":scope > .paper-remove-anchor").all():
                expect(wrapper).to_have_css("margin-left", "0px")
            first_disclosure = first_row.locator("button.session-row-disclosure")
            if first_disclosure.get_attribute("aria-expanded") != "true":
                first_disclosure.click()
            simple_outcome = first_row.get_by_role("region", name="Research outcome")
            hint = simple_outcome.locator(".advanced-outcome-hint")
            expect(hint).to_contain_text(
                "Want more detail? Turn on Advanced Outcome to see the full research findings and evidence."
            )
            dismiss_errors = page.get_by_role("button", name="Dismiss request error")
            for _ in range(4):
                if not dismiss_errors.count():
                    break
                # Animated toasts can move or expire before Playwright sees a
                # stable click target. Dispatch directly and allow exit removal.
                dismiss_errors.evaluate_all("buttons => buttons.forEach(button => button.click())")
                page.wait_for_timeout(350)
            # A concurrent poll can introduce another transient toast while
            # the loop dismisses earlier notices. It must not obscure the hint.
            expect(simple_outcome).to_be_visible()
            simple_outcome.screenshot(path="/tmp/sigma-advanced-outcome-hint.png")
            preference_link = hint.get_by_role("button", name="Advanced Outcome")
            preference_link.focus()
            expect(preference_link).to_be_focused()
            preference_link.press("Enter")
            expect(hint).to_have_count(0)
            expect(simple_outcome.locator(".outcome-subsections")).to_be_visible()
            # Advanced Outcome is a user preference shared by all projects.
            enabled = page.evaluate(
                """async () => {
                    const response = await fetch('/api/user-preferences/research-settings');
                    return (await response.json()).show_advanced_outcome_details;
                }"""
            )
            assert enabled is True
            advanced_diagnostics = simple_outcome.locator(".research-diagnostics")
            expect(advanced_diagnostics).to_be_visible()
            assert advanced_diagnostics.evaluate(
                """el => el.previousElementSibling?.classList.contains('outcome-source-material') ||
                    (el.previousElementSibling?.dataset.testid === 'knowledge-source-disclosure' &&
                     el.previousElementSibling.previousElementSibling?.dataset.testid === 'knowledge-obligations-disclosure' &&
                     el.previousElementSibling.previousElementSibling.previousElementSibling?.classList.contains('outcome-source-material'))"""
            )
            check_economics(page, session["id"])
            for session in sessions:
                row = page.locator(f'li[data-session-id="{session["id"]}"]')
                expect(row).to_be_visible(timeout=15000)
                disclosure = row.locator("button.session-row-disclosure")
                if disclosure.get_attribute("aria-expanded") != "true":
                    disclosure.click()
                outcome = row.get_by_role("region", name="Research outcome")
                conclusion = outcome.locator("details.outcome-conclusion")
                expect(conclusion).to_be_visible()
                assert conclusion.get_attribute("open") is not None
                expect(conclusion.locator(":scope > summary")).to_have_text("Conclusions so far")
                feedback = outcome.locator(".outcome-subsections > .human-interventions")
                expect(feedback).to_be_visible()
                assert feedback.evaluate(
                    "el => el.previousElementSibling.matches('.outcome-conclusion')"
                ), "Human feedback must immediately follow Conclusions so far"
                gaps = outcome.locator(".outcome-subsections").evaluate(
                    """el => {
                        const boxes = [...el.children].filter(child => child.getClientRects().length)
                            .map(child => child.getBoundingClientRect());
                        return boxes.slice(1).map((box, i) => box.top - boxes[i].bottom);
                    }"""
                )
                assert len(gaps) > 1 and all(abs(gap - 7) < 1 for gap in gaps), gaps
                prelude = outcome.locator(".outcome-evidence-prelude")
                expect(prelude).to_be_visible()
                # A lifecycle notice appears only by the Session metadata.
                # Do not repeat the Stopped/Paused guidance inside Outcome.
                pause_notice = row.locator(".session-summary .stopped-session-guidance")
                expect(pause_notice).to_be_visible()
                expect(pause_notice).to_contain_text("Stopped")
                expect(pause_notice).to_contain_text("Next:")
                expect(outcome.locator(".research-pause-guidance")).to_have_count(0)
                expect(row.get_by_role("button", name="Resume")).to_be_visible()
                if session is sessions[0]:
                    # Session Settings is content-height, auto-saving and X-only.
                    # Guard against the former stretched grid with huge blank gaps.
                    row.locator("button.session-settings-action").click()
                    settings_dialog = page.get_by_role("dialog", name="Session Settings")
                    expect(settings_dialog).to_be_visible()
                    settings_bounds = settings_dialog.bounding_box()
                    assert settings_bounds and settings_bounds["height"] < 470, settings_bounds
                    expect(settings_dialog.get_by_role("button", name="Save")).to_have_count(0)
                    expect(settings_dialog.get_by_role("button", name="Cancel")).to_have_count(0)
                    supervisor = settings_dialog.get_by_role(
                        "combobox", name="Supervisor steering level", exact=True
                    )
                    expect(supervisor).to_be_visible()
                    expect(settings_dialog.get_by_text("Unlimited", exact=True)).to_be_visible()
                    expect(
                        settings_dialog.get_by_text("Light gently prompts clarity", exact=False)
                    ).to_be_visible()
                    turns_input = settings_dialog.locator("#session-settings-turns")
                    assert turns_input.evaluate("el => el.getBoundingClientRect().width <= 90"), (
                        "Turn input should stay compact"
                    )
                    assert supervisor.evaluate(
                        "el => getComputedStyle(el).paddingLeft === '11px'"
                    ), "Supervisor selected value must align with Turns input"
                    supervisor.click()
                    option = page.get_by_role("option", name="Light")
                    expect(option).to_be_visible()
                    assert option.evaluate("el => getComputedStyle(el).paddingLeft === '11px'"), (
                        "Supervisor options must align with the selected value"
                    )
                    supervisor.click()
                    settings_dialog.get_by_role("button", name="Close Session Settings").click()
                    expect(settings_dialog).to_have_count(0)
                expect(prelude).to_contain_text("0 reported completed of 0 identified executions")
                expect(prelude).to_contain_text(
                    "No local Python or Sage computation is recorded for this session."
                )
                expect(prelude).to_contain_text(
                    "Computational claims in the agent-authored conclusion are not supported"
                )
                expect(prelude).to_contain_text("No persisted Python/SageMath execution records")
                assert prelude.evaluate(
                    "element => (element.compareDocumentPosition(element.parentElement.querySelector('.outcome-subsections')) & Node.DOCUMENT_POSITION_FOLLOWING) !== 0"
                ), "Saved computation provenance must precede the Advanced Outcome narrative"
                expect(conclusion).to_contain_text("The investigation is paused")
                # Conclusion has no duplicate Markdown action. The Outcome
                # heading controls formatting for research sections.
                expect(conclusion.locator(":scope > .sigma-render-toggle")).to_have_count(0)
                source_toggle = outcome.locator(".outcome-heading-title > .sigma-render-toggle")
                expect(source_toggle).to_be_visible()
                expect(source_toggle).to_have_attribute("aria-pressed", "false")
                expect(conclusion.locator(".outcome-markdown .katex").first).to_be_visible()
                expect(conclusion.locator(".outcome-markdown .katex-error")).to_have_count(0)
                finding = conclusion.locator(".outcome-markdown h3").first
                expect(finding).to_be_visible()
                expect(finding).to_have_text("Preliminary finding")
                expect(conclusion.locator(".outcome-markdown .katex").first).to_be_visible()
                math_nodes = conclusion.locator(".outcome-markdown .katex")
                annotations = math_nodes.evaluate_all(
                    'nodes => nodes.map(node => node.querySelector("annotation")?.textContent || "")'
                )
                # Inline Unicode comparisons must not fuse TeX control words,
                # and quotients must not replace only the subscript's operand.
                assert not any(
                    fragment in annotation
                    for annotation in annotations
                    for fragment in ("\\leexp", "\\get", "w_\\frac")
                ), annotations
                assert any("\\le exp" in value for value in annotations), annotations
                assert math_nodes.count() >= 8, (
                    f"Expected at least eight mathematical spans, got {math_nodes.count()}: "
                    f"{annotations}"
                )
                fraction_count = conclusion.locator(".outcome-markdown .katex mfrac").count()
                assert fraction_count >= 2, (
                    f"Expected two rendered fractions, got {fraction_count}: {annotations}"
                )
                assert any(
                    "\\zeta(s)" in value and "\\frac{s}{s-1}" in value for value in annotations
                ), annotations
                assert any("\\ne0" in value for value in annotations), annotations
                assert any("\\sigma\\ge1" in value for value in annotations), annotations
                assert any("\\frac{1}{256(4T+9)^4(2T+4)}" in value for value in annotations), (
                    annotations
                )
                assert conclusion.locator(".outcome-markdown .katex msup").count() >= 1
                assert conclusion.locator(".outcome-markdown .katex msub").count() >= 1
                expect(conclusion.locator(".outcome-markdown .katex-error")).to_have_count(0)
                expect(conclusion.locator(".outcome-markdown img")).to_have_count(0)
                expect(conclusion.locator(".outcome-markdown")).to_contain_text(
                    "A model_output label remains ordinary prose"
                )
                assert all(
                    "model_output" not in text
                    for text in conclusion.locator(".outcome-markdown .katex").all_inner_texts()
                )
                expect(conclusion.locator(".outcome-markdown")).not_to_contain_text(
                    "### Preliminary finding"
                )
                expect(conclusion.locator(".outcome-markdown .katex").first).to_be_visible()
                expect(conclusion.locator(".outcome-markdown")).to_contain_text(
                    "The investigation is paused; this is not a completed conclusion."
                )
                page.mouse.move(1300, 900)
                conclusion.screenshot(path="/tmp/sigma-conclusion-typeset-desktop.png")
                # First click turns on all research sections; second returns
                # to saved text, including Conclusion.
                source_toggle.click()
                expect(source_toggle).to_have_attribute("aria-pressed", "true")
                source_toggle.click()
                expect(conclusion.locator(".outcome-conclusion-source")).to_be_visible()
                expect(source_toggle).to_have_attribute("aria-pressed", "false")
                expect(conclusion.locator(".outcome-conclusion-source")).to_contain_text(
                    "ζ(s)=s/(s−1)"
                )
                assert (
                    conclusion.locator(".outcome-conclusion-source").evaluate(
                        "element => element.textContent"
                    )
                    == session["outcome"]["conclusion"]
                )
                expect(conclusion.locator(".outcome-conclusion-source")).not_to_contain_text("$")
                reasoning_plain = outcome.locator(".outcome-reasoning-subsection")
                reasoning_plain.locator(":scope > summary").click()
                plain_review = reasoning_plain.locator(".solution-review")
                expect(plain_review).to_be_visible()
                assert plain_review.evaluate(
                    """el => {
                        const css = getComputedStyle(el);
                        return css.borderTopWidth === '0px' && css.paddingTop === '0px'
                            && css.marginTop === '0px';
                    }"""
                )
                proof_step = plain_review.locator(":scope > ol > li > details").first
                proof_step.locator(":scope > summary").click()
                proof_body = proof_step.locator(":scope > .outcome-subsection-content")
                expect(proof_body).to_be_visible()
                assert proof_body.evaluate(
                    """el => getComputedStyle(el).paddingLeft ===
                        getComputedStyle(el.closest('.solution-review').parentElement).paddingLeft"""
                ), "Proof step content must have standard subsection padding"
                reasoning_plain.locator(":scope > summary").click()
                source_toggle.click()
                expect(source_toggle).to_have_attribute("aria-pressed", "true")
                expect(conclusion.locator(".outcome-markdown h3").first).to_have_text(
                    "Preliminary finding"
                )
                # Markdown headings belong inside the compact research
                # disclosure, not at document-cover typography sizes.
                reasoning = outcome.locator(".outcome-reasoning-subsection")
                reasoning.locator(":scope > summary").click()
                heading = reasoning.locator(".outcome-markdown h1").first
                subheading = reasoning.locator(".outcome-markdown h2").first
                expect(heading).to_have_text("Reasoning / proof")
                expect(subheading).to_have_text("Investigated problem")
                # React may replace an already matched Markdown node during
                # the advanced-view preference refresh. A detached element's
                # computed fontSize is "" in Chromium, and parseFloat gives
                # NaN. Sample both *connected and laid-out* headings from one
                # current DOM snapshot, retaining the original strict limits.
                font_sizes = page.wait_for_function(
                    """sessionId => {
                        const row = document.querySelector(
                            'li[data-session-id="' + sessionId + '"]'
                        );
                        const section = row?.querySelector('.outcome-reasoning-subsection');
                        const first = section?.querySelector('.outcome-markdown h1');
                        const second = section?.querySelector('.outcome-markdown h2');
                        if (!first?.isConnected || !second?.isConnected
                                || !first.getClientRects().length
                                || !second.getClientRects().length) {
                            return false;
                        }
                        const h1 = Number.parseFloat(getComputedStyle(first).fontSize);
                        const h2 = Number.parseFloat(getComputedStyle(second).fontSize);
                        return Number.isFinite(h1) && Number.isFinite(h2)
                            ? { h1, h2 } : false;
                    }""",
                    arg=session["id"],
                    timeout=5000,
                ).json_value()
                assert font_sizes["h1"] <= 20, f"Outcome H1 too large: {font_sizes}"
                assert font_sizes["h2"] <= 17, f"Outcome H2 too large: {font_sizes}"
                outcome.locator(".outcome-evidence-subsection > summary").click()
                expect(outcome.locator(".outcome-evidence-subsection")).to_be_visible()
                artifact_summary = outcome.locator(
                    ".research-artifacts > ol > li > details > summary"
                ).first
                expect(artifact_summary).to_be_visible()
                expect(artifact_summary.locator(":scope > .disclosure-chevron")).to_have_count(1)
                # Preference refresh can replace the entire session row. Measure
                # one connected, laid-out snapshot, not an expired element handle.
                artifact_alignment = """sessionId => {
                    const row = document.querySelector(
                        'li[data-session-id="' + sessionId + '"]'
                    );
                    const el = row?.querySelector(
                        '.outcome-evidence-subsection .research-artifacts > ol > li'
                        + ' > details > summary'
                    );
                    const arrows = el?.querySelectorAll(':scope > .disclosure-chevron');
                    const arrow = arrows?.[0];
                    if (!el?.isConnected || !arrow?.isConnected
                            || !el.getClientRects().length || !arrow.getClientRects().length) {
                        return null;
                    }
                    const style = getComputedStyle(el);
                    const arrowStyle = getComputedStyle(arrow);
                    const rect = arrow.getBoundingClientRect();
                    const top = el.getBoundingClientRect().top
                        + parseFloat(style.borderTopWidth) + parseFloat(style.paddingTop);
                    const lineHeight = parseFloat(style.lineHeight);
                    const center = rect.top + rect.height / 2;
                    const before = getComputedStyle(el, '::before').content;
                    return {
                        display: style.display, alignSelf: arrowStyle.alignSelf,
                        top, center, lineHeight, width: rect.width, height: rect.height, before,
                        count: arrows.length, arrowTop: rect.top,
                        valid: arrows.length === 1 && style.display === 'flex'
                            && ['flex-start', 'flow-start'].includes(arrowStyle.alignSelf)
                            && rect.width > 0 && rect.height > 0
                            && Number.isFinite(lineHeight) && rect.top >= top - 1
                            && center <= top + lineHeight
                            && ['none', 'normal'].includes(before),
                    };
                }"""
                try:
                    page.wait_for_function(
                        f"sessionId => ({artifact_alignment})(sessionId)?.valid === true",
                        arg=session["id"],
                        timeout=5000,
                    )
                except PlaywrightTimeoutError as exc:
                    layout = page.evaluate(artifact_alignment, session["id"])
                    page.screenshot(path=str(SCREENSHOT_DIR / "artifact-chevron-failure.png"))
                    raise AssertionError(
                        f"Expected one chevron on the first text line; computed layout: {layout}"
                    ) from exc
                expect(outcome).to_contain_text("Bound the pieces made by the new line")
                expect(outcome).to_contain_text("The intersection bound yields at most n pieces.")
                page.screenshot(
                    path=str(SCREENSHOT_DIR / "sigma-increment13-advanced-desktop.png"),
                    full_page=True,
                )

            page.reload()
            first_row = page.locator(f'li[data-session-id="{sessions[0]["id"]}"]')
            if (
                first_row.locator("button.session-row-disclosure").get_attribute("aria-expanded")
                != "true"
            ):
                first_row.locator("button.session-row-disclosure").click()
            expect(first_row.locator("details.outcome-conclusion")).to_have_attribute("open", "")
            expect(first_row.locator("details.outcome-conclusion")).to_contain_text(
                "The investigation is paused"
            )
            expect(first_row.locator(".advanced-outcome-hint")).to_have_count(0)

            page.set_viewport_size({"width": 375, "height": 812})
            for session in sessions:
                row = page.locator(f'li[data-session-id="{session["id"]}"]')
                if (
                    row.locator("button.session-row-disclosure").get_attribute("aria-expanded")
                    != "true"
                ):
                    row.locator("button.session-row-disclosure").click()
                conclusion = row.locator("details.outcome-conclusion")
                expect(conclusion).to_be_visible()
                assert conclusion.get_attribute("open") is not None
            page.screenshot(
                path=str(SCREENSHOT_DIR / "sigma-increment13-advanced-mobile.png"),
                full_page=True,
            )
            mobile_row = page.locator(f'li[data-session-id="{sessions[0]["id"]}"]')
            mobile_conclusion = mobile_row.locator("details.outcome-conclusion")
            expect(mobile_conclusion.locator(":scope > .sigma-render-toggle")).to_have_count(0)
            expect(
                mobile_row.locator(".outcome-heading-title > .sigma-render-toggle")
            ).to_be_visible()
            expect(mobile_conclusion.locator(".outcome-markdown .katex").first).to_be_visible()
            expect(mobile_conclusion.locator(".outcome-markdown .katex-error")).to_have_count(0)
            for width in (375, 320):
                page.set_viewport_size({"width": width, "height": 812})
                overflow = page.evaluate(
                    "({width: document.documentElement.clientWidth, "
                    "scroll: document.documentElement.scrollWidth})"
                )
                assert overflow["scroll"] <= overflow["width"], overflow
                assert mobile_conclusion.locator(".outcome-markdown .katex").count() >= 8
                mobile_conclusion.screenshot(path=f"/tmp/sigma-conclusion-typeset-{width}.png")
            page.mouse.move(1400, 10)
            # The Outcome-display preference is user-scoped, not part of
            # the small per-project Settings dialog. Persist it and reload.
            result = page.evaluate(
                """async () => {
                    const response = await fetch('/api/user-preferences/research-settings', {
                        method: 'PUT',
                        headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({show_advanced_outcome_details: false}),
                    });
                    return response.status;
                }"""
            )
            assert result == 200
            page.reload()
            row = page.locator(f'li[data-session-id="{sessions[0]["id"]}"]')
            expect(row.locator(".outcome-simple")).to_be_visible()
            simple_diagnostics = row.locator(".research-diagnostics")
            expect(simple_diagnostics).to_be_visible()
            assert simple_diagnostics.evaluate(
                """el => el.previousElementSibling?.classList.contains('outcome-source-material') ||
                    (el.previousElementSibling?.dataset.testid === 'knowledge-source-disclosure' &&
                     el.previousElementSibling.previousElementSibling?.dataset.testid === 'knowledge-obligations-disclosure' &&
                     el.previousElementSibling.previousElementSibling.previousElementSibling?.classList.contains('outcome-source-material'))"""
            )
            expect(row.locator(".session-summary .stopped-session-guidance")).to_be_visible()
            expect(row.locator(".session-outcome .research-pause-guidance")).to_have_count(0)
            expect(row.locator(".advanced-outcome-hint")).to_contain_text(
                "Want more detail? Turn on Advanced Outcome to see the full research findings and evidence."
            )
            expect(row.locator(".outcome-simple .katex").first).to_be_visible()
            expect(row.locator(".outcome-simple .outcome-markdown")).to_contain_text(
                "meromorphic continuation"
            )
            expect(row.locator(".outcome-simple .outcome-summary-text")).to_contain_text("…")
            expect(row.locator(".outcome-simple .outcome-markdown .katex").first).to_be_visible()
            expect(row.locator(".outcome-simple .outcome-markdown .katex-error")).to_have_count(0)
            expect(row.locator(".outcome-conclusion-format-note")).to_have_count(0)
            # Simple Outcome is controlled by its heading Markdown button alone.
            # Advanced Conclusion has its own control; simple mode must not duplicate it.
            expect(row.locator(".outcome-simple .sigma-render-toggle")).to_have_count(0)
            expect(row.locator(".outcome-heading-title > .sigma-render-toggle")).to_be_visible()
            expect(
                row.get_by_role("button", name="Format all research sections as Markdown")
            ).to_have_attribute("aria-pressed", "false")
            prelude = row.locator(".outcome-evidence-prelude")
            expect(prelude).to_contain_text("0 reported completed of 0 identified executions")
            expect(prelude).to_contain_text(
                "No local Python or Sage computation is recorded for this session."
            )
            expect(prelude).to_contain_text(
                "Computational claims in the agent-authored conclusion are not supported"
            )
            assert prelude.evaluate(
                "element => (element.compareDocumentPosition("
                "element.parentElement.querySelector('.outcome-simple')) & "
                "Node.DOCUMENT_POSITION_FOLLOWING) !== 0"
            ), "Simple Outcome must not put authored prose before the saved ledger"

            for width in (375, 320):
                page.set_viewport_size({"width": width, "height": 812})
                expect(prelude).to_be_visible()
                if width == 375:
                    row.locator(".session-outcome").screenshot(
                        path="/tmp/sigma-advanced-outcome-hint-mobile.png"
                    )
                overflow = page.evaluate(
                    "({width: document.documentElement.clientWidth, "
                    "scroll: document.documentElement.scrollWidth})"
                )
                assert overflow["scroll"] <= overflow["width"], overflow
                page.screenshot(
                    path=str(SCREENSHOT_DIR / f"sigma-increment13-simple-{width}.png"),
                    full_page=True,
                )

            saved_record = json.loads(
                (sessions_path / f"{session['id']}.json").read_text(encoding="utf-8")
            )
            assert saved_record["outcome"]["conclusion"] == session["outcome"]["conclusion"]
            # Adversarial, no-provider record: one saved timeout must never count as success.
            inspected = sessions[0]
            inspected["artifacts"][-1].setdefault("investigator_output", {})["python_execution"] = {
                "id": "offline-timeout",
                "runtime": "python",
                "status": "timeout",
                "source": "print('nothing measured')",
                "stderr": "Timed out before producing a measurement",
            }
            # A metadata-only completed status is not evidence of a recorded
            # measurement. Check the warning alongside a distinct timeout.
            inspected.setdefault("steps", []).append(
                {
                    "id": "missing-output-step",
                    "output": {
                        "python_execution": {
                            "id": "offline-reported-only",
                            "runtime": "python",
                            "status": "completed",
                        }
                    },
                }
            )
            (sessions_path / f"{inspected['id']}.json").write_text(
                json.dumps(inspected, ensure_ascii=False), encoding="utf-8"
            )
            page.reload()
            saved_row = page.locator(f'li[data-session-id="{inspected["id"]}"]')
            expect(saved_row).to_be_visible(timeout=15000)
            disclosure = saved_row.locator("button.session-row-disclosure")
            if disclosure.get_attribute("aria-expanded") != "true":
                disclosure.click()
            prelude = saved_row.locator(".outcome-evidence-prelude")
            expect(prelude).to_contain_text("1 reported completed of 2 identified executions")
            expect(prelude).to_contain_text(
                "1 completed-status record(s) do not include recorded source and output"
            )
            prelude.locator("summary").click()
            expect(prelude).to_contain_text("offline-timeout")
            expect(prelude).to_contain_text("timeout")
            expect(prelude).to_contain_text("offline-reported-only")
            expect(prelude).to_contain_text("source unavailable, output unavailable")
            expect(saved_row.locator(".outcome-simple")).to_be_visible()
            page.screenshot(
                path=str(SCREENSHOT_DIR / "sigma-increment13-timeout-mobile.png"),
                full_page=True,
            )
            # The exact provider-input disclosure must also avoid rendering
            # its large JSON body until the user explicitly opens it.
            audits = saved_row.locator("details.context-used-disclosure").filter(
                has_text="Exact provider input"
            )
            if audits.count():
                audit = audits.first
                expect(audit.locator("pre")).to_have_count(0)
                audit.locator("summary").click()
                expect(audit.locator("pre")).to_have_count(2)
                audit.locator("summary").click()
                expect(audit.locator("pre")).to_have_count(0)

            # Closed historical sessions must not construct full hidden
            # provider-input/provenance DOM trees. The real project snapshot
            # can accumulate many megabytes of saved agent input.
            if disclosure.get_attribute("aria-expanded") != "false":
                disclosure.click()
            expect(disclosure).to_have_attribute("aria-expanded", "false")
            expect(saved_row.locator(".outcome-provenance-list")).to_have_count(0)
            disclosure.click()
            expect(saved_row.get_by_role("region", name="Research outcome")).to_be_visible()

            # Real Chromium projection of typed private diagnostics. Inject only
            # read-model fields into the actual authenticated Session response.
            diag_page = browser.new_page(viewport={"width": 390, "height": 844})
            diagnostic_requests = []
            diag_page.on(
                "request",
                lambda request: (
                    diagnostic_requests.append(request.url) if request.method != "GET" else None
                ),
            )

            foreign_diagnostics = False

            def typed_diagnostics(route):
                original = route.fetch()
                payload = original.json()
                for item in payload.get("sessions", []):
                    if item["id"] != inspected["id"]:
                        continue
                    item["supervisor_reviews"] = [
                        {
                            "cycle": 1,
                            "assessment": {
                                "action": "nudge",
                                "guidance": "What has changed in your own reasoning?",
                            },
                            "original_process_proposal": {"guidance": "SECRET_RAW_TARGET"},
                            "input_observation": {
                                "researcher_access_blockers": [
                                    {
                                        "role": "investigator",
                                        "kind": "mandatory_source_omitted",
                                    },
                                    {
                                        "role": "skeptic",
                                        "kind": "final_retrieval_gap",
                                        "counts": {"not_found_or_inaccessible": 1},
                                        "target": "SECRET_RAW_TARGET",
                                    },
                                ],
                                "participant_access": {
                                    "investigator": {
                                        "guidance_receipt": "accepted_response_not_acknowledgment"
                                    },
                                },
                            },
                        }
                    ]
                    item["provider_usage_limited"] = True
                    metrics = item["outcome"]["metrics"]
                    metrics["sources"]["session_id"] = (
                        "foreign-session" if foreign_diagnostics else item["id"]
                    )
                    metrics["resources"] = {
                        "provider_limit_categories": {"subscription_usage_exhausted": 1},
                        "ledger_inventory_complete": True,
                        "ledger_call_counts": {"unknown": 1},
                        "ledger_cost_bound_usd_by_status": {"unknown": 0.12},
                        "reserved_tokens": 900,
                        "reserved_cost_usd": 0.12,
                        "tool_capabilities": {
                            "python": {"available": False, "observed_at": "2026-01-01T00:00:00Z"},
                        },
                    }
                    metrics["economics"] = {
                        "session": {
                            "input_tokens": {"known_subtotal": 17, "total": None},
                            "output_tokens": {"known_subtotal": None, "total": None},
                        },
                        "attempts": [
                            {"role": "supervisor", "status": "failed", "attempt_status": "unknown"},
                            {"role": "compiler", "status": "failed"},
                        ],
                    }
                route.fulfill(
                    status=original.status,
                    content_type="application/json",
                    body=json.dumps(payload),
                )

            diag_page.route("**/api/projects/research-sessions?*", typed_diagnostics)
            diag_page.goto(f"{ui_url}/project?path={quote(str(project_path), safe='')}")
            diag_row = diag_page.locator(f'li[data-session-id="{inspected["id"]}"]')
            expect(diag_row).to_be_visible(timeout=15000)
            diag_toggle = diag_row.locator("button.session-row-disclosure")
            if diag_toggle.get_attribute("aria-expanded") != "true":
                diag_toggle.click()
            diag = diag_row.locator(".research-diagnostics")
            expect(diag).to_be_visible()
            diag_summary = diag.locator(":scope > summary")
            chevron = diag_summary.locator(".disclosure-chevron")
            standard_chevron = diag_row.locator(
                ".outcome-source-material > summary .disclosure-chevron"
            )
            expect(chevron).to_be_visible()
            assert chevron.evaluate(
                "el => el.getBoundingClientRect().width"
            ) == standard_chevron.evaluate("el => el.getBoundingClientRect().width")
            closed_transform = chevron.evaluate("el => getComputedStyle(el).transform")
            diag_summary.focus()
            diag_page.keyboard.press("Enter")
            expect(diag).to_have_attribute("open", "")
            assert diag.evaluate(
                """el => el.previousElementSibling?.classList.contains('outcome-source-material') ||
                    (el.previousElementSibling?.dataset.testid === 'knowledge-source-disclosure' &&
                     el.previousElementSibling.previousElementSibling?.dataset.testid === 'knowledge-obligations-disclosure' &&
                     el.previousElementSibling.previousElementSibling.previousElementSibling?.classList.contains('outcome-source-material'))"""
            )
            expect(chevron).not_to_have_css("transform", closed_transform)
            groups = diag.locator(".diagnostic-group")
            expect(groups).to_have_count(4)
            expect(diag.locator(".diagnostic-group[open]")).to_have_count(0)
            first = groups.first.locator(":scope > summary")
            first.click()
            expect(diag.locator(".diagnostic-group[open]")).to_have_count(1)
            first.click()
            expect(diag.locator(".diagnostic-group[open]")).to_have_count(0)
            for group in groups.all():
                group.locator(":scope > summary").click()
            expect(diag.locator(".diagnostic-group[open]")).to_have_count(4)
            records = diag.locator("details.diagnostic-record")
            assert records.count() > 0
            expect(diag.locator("details.diagnostic-record[open]")).to_have_count(0)
            for record in records.all():
                record.locator(":scope > summary").click()
            evidence_label = first.locator("[data-tooltip]")
            evidence_label.hover()
            expect(diag_page.get_by_role("tooltip")).to_contain_text("What evidence agents")
            diag_page.mouse.move(0, 0)
            expect(diag_page.get_by_role("tooltip")).not_to_be_visible()
            first.focus()
            first.press("Tab")
            expect(evidence_label).to_be_focused()
            assert evidence_label.evaluate("el => el.matches(':focus-visible')")
            expect(diag_page.get_by_role("tooltip")).to_contain_text("What evidence agents")
            expect(diag.get_by_role("region", name="Evidence and access")).to_contain_text(
                "Mandatory source omitted"
            )
            expect(diag.get_by_role("region", name="Evidence and access")).to_contain_text(
                "Not found or inaccessible"
            )
            expect(diag.get_by_role("region", name="Agent process guidance")).to_contain_text(
                "What has changed in your own reasoning?"
            )
            expect(diag.get_by_role("region", name="Provider and funding")).to_contain_text(
                "17 known subtotal; total unknown"
            )
            expect(diag).to_contain_text("Subscription usage exhausted")
            expect(diag).to_contain_text("Supervisor · Failed")
            expect(diag).to_contain_text("Compiler · Failed")
            expect(diag).to_contain_text("retained bound $0.12")
            expect(diag).to_contain_text("Python: Unavailable at saved observation")
            expect(diag).to_contain_text("SageMath: Availability unknown")
            expect(diag).not_to_contain_text("SECRET_RAW_TARGET")
            for width in (390, 1440):
                diag_page.set_viewport_size({"width": width, "height": 844})
                assert diag.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
            assert not any("/research-sessions/" in url for url in diagnostic_requests)
            foreign_diagnostics = True
            diag_page.reload()
            expect(diag_row).to_be_visible(timeout=15000)
            if diag_toggle.get_attribute("aria-expanded") != "true":
                diag_toggle.click()
            expect(diag).to_have_count(0)
            diag_page.close()
            print(
                "PASS bounded researcher diagnostics, separate guidance, funding and capabilities"
            )

            # One malformed historical Outcome must leave the project shell
            # and saved session controls accessible, not blank the app.
            diagnostic = browser.new_page(viewport={"width": 1280, "height": 880})

            def malformed_saved_outcome(route):
                original = route.fetch()
                response = original.json()
                if response.get("sessions"):
                    item = response["sessions"][0]
                    item["outcome"]["solution_review"]["strategy_findings"] = [
                        {
                            "strategy_title": "Malformed saved review",
                            "reasoning_steps": None,
                        }
                    ]
                route.fulfill(
                    status=original.status,
                    content_type="application/json",
                    body=json.dumps(response),
                )

            diagnostic.route("**/api/projects/research-sessions?*", malformed_saved_outcome)
            diagnostic.goto(f"{ui_url}/project?path={quote(str(project_path), safe='')}")
            expect(diagnostic.get_by_role("heading", name="Strategies")).to_be_visible()
            diagnostic_row = diagnostic.locator(f'li[data-session-id="{session["id"]}"]')
            expect(diagnostic_row).to_be_visible()
            diagnostic_disclosure = diagnostic_row.locator("button.session-row-disclosure")
            if diagnostic_disclosure.get_attribute("aria-expanded") != "true":
                diagnostic_disclosure.click()
            expect(diagnostic.get_by_role("alert").filter(has_text="Session 1")).to_contain_text(
                "could not be displayed"
            )
            expect(diagnostic.get_by_role("heading", name="Strategies")).to_be_visible()
            diagnostic.close()

            # Compilation is session-wide: do not render fanout status or
            # concurrency counts until the compiler has completed/fallen back.
            compilation_context = browser.new_context(viewport={"width": 1440, "height": 844})
            compilation_page = compilation_context.new_page()
            compilation_page_errors: list[str] = []
            compilation_page.on(
                "pageerror", lambda error: compilation_page_errors.append(str(error))
            )
            stage_ids: dict[str, str] = {}
            # Fetch the real saved session list once, before installing the
            # browser route. Fetching and decoding inside an asynchronous
            # route callback can outlive its page during browser teardown,
            # causing an unrelated "Response has been disposed" failure.
            baseline_response = compilation_page.request.get(
                f"{ui_url}/api/projects/research-sessions?path={quote(str(project_path), safe='')}"
            )
            assert baseline_response.ok, baseline_response.text()
            baseline_sessions = baseline_response.json()
            assert isinstance(baseline_sessions, dict)
            assert isinstance(baseline_sessions.get("sessions"), list)

            def compilation_session_response(route):
                payload = json.loads(json.dumps(baseline_sessions))
                for index, state in enumerate(
                    ("pending", "running", "completed", "skipped", "fallback", "not_needed"),
                    start=12,
                ):
                    variant = json.loads(json.dumps(session))
                    variant_id = stage_ids.setdefault(state, str(uuid4()))
                    variant["id"] = variant_id
                    variant["session_number"] = index
                    variant["status"] = "queued" if state == "pending" else "running"
                    variant["current_action"] = (
                        "Queued"
                        if state == "pending"
                        else "Compiling research standards"
                        if state == "running"
                        else "Compiling research standards"
                        if state == "completed"
                        else "2 strategies active · shared budget"
                    )
                    variant["calls_used"] = 0 if state in {"pending", "running"} else 1
                    variant["steps"] = (
                        []
                        if state in {"pending", "running"}
                        else [
                            {
                                "id": "mock-investigator",
                                "strategy_id": "strategy-a",
                                "role": "investigator",
                                "status": "running",
                                "cycle": 1,
                            }
                        ]
                    )
                    variant["artifacts"] = []
                    variant["strategy_runs"] = [
                        {
                            "strategy_id": "strategy-a",
                            "strategy_title": "First strategy",
                            "status": "queued",
                            "current_action": "Queued",
                            "current_question": "Check the first case",
                            "cycle": 0,
                            "calls_used": 0,
                            "artifacts": [],
                        },
                        {
                            "strategy_id": "strategy-b",
                            "strategy_title": "Second strategy",
                            "status": "queued",
                            "current_action": "Queued",
                            "current_question": "Check the second case",
                            "cycle": 0,
                            "calls_used": 0,
                            "artifacts": [],
                        },
                    ]
                    variant["outcome"]["source_material"] = {
                        "status": "selected",
                        "mode": "mathematical",
                        "sources": [],
                        "compilation": {
                            "version": "research-method-compilation-v1",
                            "status": state,
                            "source_count": 2,
                        },
                    }
                    payload["sessions"].append(variant)
                route.fulfill(
                    status=200,
                    content_type="application/json",
                    body=json.dumps(payload),
                )

            compilation_page.route(
                "**/api/projects/research-sessions?*",
                compilation_session_response,
            )
            with compilation_page.expect_response(
                lambda response: "/api/projects/research-sessions?" in response.url
            ):
                compilation_page.goto(f"{ui_url}/project?path={quote(str(project_path), safe='')}")
            expect(compilation_page.get_by_role("heading", name="Strategies")).to_be_visible()
            for state, label in (
                ("pending", "Preparing research standards"),
                ("running", "Compiling research standards"),
            ):
                stage_row = compilation_page.locator(f'li[data-session-id="{stage_ids[state]}"]')
                expect(stage_row.locator(".session-strategy-live-status li")).to_have_count(1)
                expect(stage_row.locator(".session-strategy-live-status li")).to_contain_text(label)
                expect(stage_row.locator(".session-strategy-live-status")).not_to_contain_text(
                    "S1/"
                )
                expect(stage_row.locator(".session-progress-inline")).not_to_contain_text(
                    "in flight"
                )
            # A stale action label cannot revive a completed compiler barrier.
            for state in ("completed", "skipped", "fallback", "not_needed"):
                stage_row = compilation_page.locator(f'li[data-session-id="{stage_ids[state]}"]')
                expect(stage_row.locator(".session-strategy-live-status li")).to_have_count(2)
                expect(stage_row.locator(".session-strategy-live-status")).to_contain_text(
                    "S1/Investigator"
                )
                expect(stage_row.locator(".session-progress-inline")).to_contain_text(
                    "1 in flight · 1 waiting"
                )
            assert not compilation_page_errors, compilation_page_errors
            compilation_context.close()

            # The Session page is a Project subview. Its controls must be the
            # same React actions used by the existing Project session row.
            session_row = page.locator(f'li[data-session-id="{session["id"]}"]')
            expect(session_row.locator(".session-log-open-link")).to_be_visible()
            session_row.locator(".session-log-open-link").click()
            expect(page).to_have_url(re.compile(r"/session\\?"))
            logo = page.get_by_role("link", name="Go back to project page")
            expect(logo).to_have_attribute("href", re.compile(r"/project\\?"))
            expect(
                page.locator("#session-page-controls").get_by_role(
                    "button", name=f"Resume Session {session['session_number']}"
                )
            ).to_be_visible(timeout=15000)
            # The archived session has two paired turns. Wait for the transcript
            # itself, not just the independently rendered Session controls.
            expect(page.locator(".session-transcript-turn")).to_have_count(2)
            expect(page.locator(".session-transcript-turn-entries")).to_have_count(2)
            title = page.get_by_role("button", name="Restore default Session transcript expansion")
            expect(title).to_be_visible()
            title.focus()
            title.press("Enter")
            title.press("Space")
            # Check real mounted header geometry using a controlled long label.
            # The empty activity slot is retained even in this inactive session.
            for width in (1440, 390):
                page.set_viewport_size({"width": width, "height": 900})
                for label in (
                    "Session 1",
                    "Session 1 · A longer research session title with several wrapping words",
                ):
                    geometry = title.evaluate(
                        """(title, label) => {
                            title.textContent = label;
                            const heading = title.closest('h1');
                            const slot = heading.querySelector('.session-title-activity-slot');
                            const controls = heading.querySelector('#session-page-controls');
                            const close = heading.querySelector('.session-page-close');
                            const range = document.createRange();
                            range.selectNodeContents(title);
                            const fragments = Array.from(range.getClientRects());
                            const last = fragments.at(-1);
                            const bounds = element => {
                                const r = element.getBoundingClientRect();
                                return {left: r.left, right: r.right, top: r.top, bottom: r.bottom};
                            };
                            const before = [slot, controls, close].map(bounds);
                            const pulse = document.createElement('span');
                            pulse.className = 'research-running-indicator';
                            slot.append(pulse);
                            const after = [slot, controls, close].map(bounds);
                            pulse.remove();
                            return {
                                stable: JSON.stringify(before) === JSON.stringify(after),
                                ordered: title.compareDocumentPosition(slot) & 4
                                    && slot.compareDocumentPosition(controls) & 4
                                    && controls.compareDocumentPosition(close) & 4,
                                sameLine: before[0].top < last.bottom
                                    && before[0].bottom > last.top,
                                clearance: before[0].left - last.right,
                                fits: heading.scrollWidth <= heading.clientWidth + 1,
                            };
                        }""",
                        label,
                    )
                    assert geometry["stable"], geometry
                    assert geometry["ordered"], geometry
                    assert geometry["fits"], geometry
                    if width == 1440 and label == "Session 1":
                        assert geometry["sameLine"], geometry
                        assert 0 < geometry["clearance"] <= 8, geometry
            page.set_viewport_size({"width": 1440, "height": 1000})
            logo.click()
            expect(page).to_have_url(re.compile(r"/project\\?"))
            expect(page.get_by_role("heading", name="Strategies")).to_be_visible()

            assert not starts, "Fixtures must not start provider sessions"
            assert not errors, errors
            browser.close()
    finally:
        for process in (ui, api):
            process.terminate()
        for process in (ui, api):
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

print(
    "Real Chrome passed: saved plain-text RH Conclusion typeset by KaTeX by default in Simple and Advanced views; source toggle, actionable pause guidance, evidence order and desktop/mobile layouts checked; no provider calls."
)
