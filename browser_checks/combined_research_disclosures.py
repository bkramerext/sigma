"""Mandatory integrated browser smoke for all approved read-only disclosures.

Individual owners' detailed acceptance suites remain mandatory. This check
uses the existing archived saved-session fixture and real API and frontend;
it does not manufacture source, usage, or research-quality evidence.
"""

import json
import os
import re
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

REPO = Path(__file__).resolve().parents[1]
ARCHIVE = (
    REPO
    / "docs/evaluations/fixtures/t17-8-answer-free/live-session-91e96112-27ce-412e-841f-5cbf67cbba75.json"
)
CHROME = os.environ["SIGMA_BROWSER_EXECUTABLE"]


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_for(url, process):
    import urllib.error
    import urllib.request

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        assert process.poll() is None, f"Server exited: {process.returncode}"
        try:
            with urllib.request.urlopen(url, timeout=1):
                return
        except (OSError, urllib.error.URLError):
            time.sleep(0.1)
    raise AssertionError(f"Server not ready: {url}")


def open_disclosure(locator, *, ready=None):
    expect(locator).to_have_count(1)
    expect(locator).to_be_visible()
    summary = locator.locator(":scope > summary")
    expect(summary).to_be_visible()
    if locator.get_attribute("open") is None:
        summary.focus()
        expect(summary).to_be_focused()
        summary.press("Enter")
    expect(locator).to_have_attribute("open", "")
    if ready is not None:
        # Native details opens before the lazy saved snapshot has rendered.
        # Wait for actual content, not the transient loading indicator.
        expect(ready).to_be_visible()
    body = locator.inner_text().strip()
    assert len(body) > len(summary.inner_text().strip()), body


def main():
    with tempfile.TemporaryDirectory(prefix="sigma-combined-disclosures-") as temp:
        root = Path(temp)
        project_path = root / "disclosures.sigma"
        session_dir = project_path / "research-sessions"
        session_dir.mkdir(parents=True)
        archived = json.loads(ARCHIVE.read_text(encoding="utf-8"))
        session = archived["research_sessions"][0]
        session["status"] = "paused"
        session["message"] = "Paused by user. Saved research remains available."
        session["project_path"] = str(project_path.resolve())
        session_file = session_dir / f"{session['id']}.json"
        session_file.write_text(json.dumps(session, ensure_ascii=False), encoding="utf-8")
        (project_path / "project.json").write_text(
            json.dumps(archived["project"]), encoding="utf-8"
        )
        api_port, ui_port = free_port(), free_port()
        while ui_port == api_port:
            ui_port = free_port()
        api_url, ui_url = f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{ui_port}"
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("SIGMA_", "OPENAI_", "ANTHROPIC_"))
        }
        env["SIGMA_PROJECTS_ROOT"] = str(root)
        for key, name in (
            ("SIGMA_STATE_DIR", "state"),
            ("SIGMA_AUTH_HOME", "auth"),
            ("SIGMA_CLOUD_AUTH_HOME", "cloud-auth"),
        ):
            directory = root / name
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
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
            env=env,
        )
        env["SIGMA_API_TARGET"] = api_url
        ui = None
        try:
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
                    "--strictPort",
                ],
                cwd=REPO,
                env=env,
            )
            wait_for(api_url + "/openapi.json", api)
            wait_for(ui_url, ui)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(executable_path=CHROME, headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                prohibited = []
                errors = []
                paper_settings_runs: list[dict] = []
                page.on("pageerror", lambda error: errors.append(str(error)))

                def guard(route):
                    request = route.request
                    target = urlsplit(request.url)
                    if target.scheme in {"http", "https"} and target.hostname != "127.0.0.1":
                        prohibited.append((request.method, target.hostname, target.path))
                        route.abort()
                        return
                    if request.method not in {"GET", "HEAD", "OPTIONS"} and (
                        target.path.startswith("/api/projects/research-sessions/")
                        or target.path.startswith("/api/projects/text/convert")
                        or target.path.startswith("/api/projects/proposals/generate")
                        or target.path.startswith("/api/projects/papers/")
                        or target.path.startswith("/api/projects/source-material/")
                    ):
                        prohibited.append((request.method, target.path))
                        route.abort()
                        return
                    if request.method == "GET" and target.path == "/api/projects/papers":
                        # Only the paper disclosure is a controlled fixture;
                        # no paper generation or fabricated research evidence.
                        route.fulfill(
                            json={
                                "papers": [
                                    {
                                        "paper_id": "collapse-fixture",
                                        "paper_version": 1,
                                        "title": "Disclosure fixture",
                                        "download_basename": "disclosure-fixture",
                                        "created_at": "2026-01-01T00:00:00Z",
                                        "snapshot_sha256": "0" * 64,
                                        "validation_warnings": [],
                                        "pdf_available": False,
                                        "generation": {
                                            "mode": "chatgpt",
                                            "model": "gpt-6",
                                            "reasoning_effort": "high",
                                            "call_limit": 1,
                                            "editorial_stage_version": 1,
                                            "optional_stages": {
                                                "editorial_revision": "skipped",
                                                "proofreading": "skipped",
                                            },
                                        },
                                    },
                                    {
                                        "paper_id": "no-auto-score-fixture",
                                        "paper_version": 2,
                                        "title": "Opted-out paper fixture",
                                        "download_basename": "opted-out-fixture",
                                        "created_at": "2026-01-02T00:00:00Z",
                                        "snapshot_sha256": "1" * 64,
                                        "validation_warnings": [],
                                        "pdf_available": False,
                                        "generation": {
                                            "mode": "chatgpt",
                                            "model": "gpt-6",
                                            "reasoning_effort": "high",
                                            "call_limit": 1,
                                            "automatically_score_paper": False,
                                        },
                                    },
                                ],
                                "next_paper_number": 3,
                                "runs": paper_settings_runs,
                            }
                        )
                        return
                    if (
                        paper_settings_runs
                        and request.method == "GET"
                        and target.path == "/api/projects/papers/progress"
                    ):
                        route.fulfill(json={"runs": paper_settings_runs, "progress": None})
                        return
                    if request.method == "GET" and target.path in {
                        "/api/projects/papers/collapse-fixture",
                        "/api/projects/papers/no-auto-score-fixture",
                    }:
                        route.fulfill(status=404, json={"error": "Read-only disclosure fixture"})
                        return
                    if (
                        request.method == "GET"
                        and target.path == "/api/projects/research-presence"
                        and request.url.startswith(ui_url + "/api/")
                    ):
                        # Keep the real streaming response on the configured Vite proxy.
                        route.continue_(
                            headers={**request.headers, "origin": "http://127.0.0.1:5173"}
                        )
                        return
                    if request.url.startswith(ui_url + "/api/"):
                        # Match the isolated knowledge browser fixture: forward only
                        # local API requests with the already trusted dev origin.
                        route.fulfill(
                            response=route.fetch(
                                url=request.url.replace(ui_url, api_url, 1),
                                headers={**request.headers, "origin": "http://127.0.0.1:5173"},
                                max_retries=3 if request.method == "GET" else 0,
                            )
                        )
                    else:
                        route.continue_()

                page.route("**/*", guard)
                # An ordinary saved-session return link must still reveal the
                # exact header. It must not inherit the Q/A Outcome intent.
                url = (
                    ui_url
                    + "/project?"
                    + urlencode({"path": str(project_path), "reveal_session": session["id"]})
                )
                page.goto(url)
                row = page.locator(f'li[data-session-id="{session["id"]}"]')
                header = row.locator("button.session-row-disclosure")
                expect(header).to_have_attribute("aria-expanded", "true", timeout=20000)
                expect(row).to_have_class(re.compile("citation-highlight"))
                page.wait_for_function(
                    """id => {
                      const row = document.querySelector(
                        'li[data-session-id="' + CSS.escape(id) + '"]');
                      const header = row?.querySelector('.session-row-disclosure');
                      const viewport = row?.closest('.workspace-content');
                      if (!header || !viewport) return false;
                      const rect = header.getBoundingClientRect();
                      const frame = viewport.getBoundingClientRect();
                      const max = Math.max(0, viewport.scrollHeight - viewport.clientHeight);
                      const wanted = Math.max(0, Math.min(max,
                        viewport.scrollTop + rect.top - frame.top - 20));
                      return rect.top >= frame.top - 1 && rect.bottom <= frame.bottom + 1
                        && Math.abs(wanted - viewport.scrollTop) <= 3;
                    }""",
                    arg=session["id"],
                )
                outcome = row.get_by_role("region", name="Research outcome")
                expect(outcome).to_be_visible()
                hint = outcome.locator(".advanced-outcome-hint")
                if hint.is_visible():
                    hint.get_by_role("button", name="Advanced Outcome").click()
                expect(outcome.locator(".outcome-subsections")).to_be_visible()
                # Allow the existing legacy read/migration path to complete
                # before observing the read-only disclosure interaction.
                response = page.request.get(
                    ui_url
                    + "/api/projects/research-sessions?"
                    + urlencode({"path": str(project_path)})
                )
                assert response.ok, response.status
                saved_view = next(
                    item for item in response.json()["sessions"] if item["id"] == session["id"]
                )
                economics = saved_view["outcome"]["metrics"]["economics"]
                assert economics["version"] == 1
                baseline = session_file.read_bytes()
                evidence = outcome.locator(".outcome-evidence-subsection")
                open_disclosure(evidence)
                artifact = evidence.locator(".research-artifacts > ol > li > details").first
                open_disclosure(artifact)
                validated = artifact.locator(".research-artifact-content > details").filter(
                    has=page.locator("summary.validated-role-outputs-heading")
                )
                summary = validated.locator(":scope > summary")
                expect(summary).to_have_text("Full validated role outputs")
                open_disclosure(validated)
                for label in ("Investigator", "Skeptic"):
                    peer = validated.locator(":scope > details > summary").filter(
                        has_text=re.compile("^" + label + "$")
                    )
                    expect(peer).to_be_visible()
                    expect(peer).to_have_css("font-weight", "600")
                expect(summary).to_have_css("font-weight", "600")
                expect(summary.locator(".disclosure-chevron")).to_be_visible()
                summary.press("Enter")
                expect(validated).not_to_have_attribute("open", "")
                artifact.locator(":scope > summary").click()
                evidence.locator(":scope > summary").click()
                obligations_group = outcome.get_by_test_id("knowledge-obligations-disclosure")
                source_group = outcome.get_by_test_id("knowledge-source-disclosure")
                diagnostics = outcome.get_by_test_id("research-diagnostics-disclosure")
                expect(diagnostics.locator(":scope > summary")).to_have_text("Research Diagnostics")
                assert obligations_group.evaluate(
                    """el => el.previousElementSibling?.classList.contains('outcome-source-material')
                        && el.nextElementSibling?.dataset.testid === 'knowledge-source-disclosure'
                        && el.nextElementSibling?.nextElementSibling?.classList.contains('research-diagnostics')"""
                )
                for group, title, metadata in (
                    (obligations_group, "Research ledger: Obligations", "open"),
                    (source_group, "Research ledger: Source quality", "recorded sources"),
                ):
                    summary = group.locator(":scope > summary")
                    expect(summary).to_have_attribute("aria-label", title)
                    expect(group).not_to_have_attribute("open", "")
                    expect(summary.locator(".knowledge-summary")).to_contain_text(metadata)
                    assert summary.evaluate(
                        """el => {
                            const title = el.querySelector('.knowledge-heading-text > span');
                            const meta = el.querySelector('.knowledge-summary');
                            const peer = el.closest('.outcome-subsections')
                                .querySelector('.research-diagnostics > summary');
                            const t = getComputedStyle(title), m = getComputedStyle(meta);
                            return t.fontSize === getComputedStyle(peer).fontSize
                                && Number.parseFloat(m.fontSize) < Number.parseFloat(t.fontSize)
                                && m.color !== t.color && m.fontWeight === '400'
                                && meta.getBoundingClientRect().top >= title.getBoundingClientRect().bottom;
                        }"""
                    ), "Ledger title and collapsed metadata must match the session disclosure style"
                metrics = outcome.locator(".outcome-advanced > details").filter(
                    has=page.locator("summary").filter(has_text=re.compile(r"^Metrics$"))
                )
                assessments = outcome.locator(".outcome-strategy-assessments")
                open_disclosure(assessments)
                for card in assessments.locator(
                    ".outcome-assessment, .coordinator-portfolio-review"
                ).all():
                    assert card.evaluate(
                        """el => {
                            const reference = el.closest('.outcome-advanced')
                                .querySelector(':scope > details > summary[data-tooltip]');
                            const own = getComputedStyle(el);
                            const heading = getComputedStyle(el.querySelector(':scope > summary'));
                            const peer = getComputedStyle(reference);
                            return own.paddingTop === '0px' && own.paddingBottom === '0px'
                                && heading.paddingTop === peer.paddingTop
                                && heading.paddingBottom === peer.paddingBottom;
                        }"""
                    ), "Assessment disclosure must use ordinary section dimensions"
                assessments.locator(":scope > summary").click()
                disclosures = (obligations_group, source_group, diagnostics, metrics)
                open_disclosure(
                    source_group, ready=source_group.get_by_role("region", name="Source quality")
                )
                expect(obligations_group).not_to_have_attribute("open", "")
                open_disclosure(
                    obligations_group,
                    ready=obligations_group.get_by_role("region", name="Obligations"),
                )
                expect(source_group).to_have_attribute("open", "")
                open_disclosure(diagnostics)
                open_disclosure(metrics)
                expect(source_group.locator(".sigma-source-quality")).to_be_visible()
                expect(diagnostics).to_contain_text("Recorded observations")
                expect(
                    diagnostics.get_by_text(
                        re.compile(
                            r"\d+ recent blocker observations · \d+ recorded problem attempts"
                        )
                    )
                ).to_be_visible()
                expect(metrics.locator(".research-economics")).to_be_visible()
                metrics.get_by_text("Token usage", exact=True).click()
                usage = metrics.get_by_role("region", name="Token usage")
                totals = usage.locator(":scope > dl.economics-values")
                for key, label in (
                    ("input_tokens", "Input tokens"),
                    ("output_tokens", "Output tokens"),
                ):
                    metric = economics["session"][key]
                    displayed = (
                        totals.locator(":scope > div")
                        .filter(has=page.get_by_text(label, exact=True))
                        .locator("dd")
                    )
                    if economics["session"]["inventory_complete"] and metric["total"] is not None:
                        expect(displayed).to_contain_text(f"{metric['total']:,}")
                    else:
                        expect(displayed).to_contain_text("Unavailable")
                        if metric["known_subtotal"] is not None:
                            expect(displayed).to_contain_text(
                                f"At least {metric['known_subtotal']:,} recorded"
                            )
                usage.get_by_text("Usage breakdown", exact=True).click()
                for group, prefix in (("roles", "Role"), ("strategies", "Strategy")):
                    if economics[group]:
                        scope = (
                            usage.locator(".economics-usage-row")
                            .filter(has_text=re.compile(r"^" + prefix + " ·"))
                            .first
                        )
                        expect(scope).to_be_visible()
                        expect(scope.locator("dl")).to_be_visible()
                if economics["turns"]:
                    turn = (
                        usage.locator("details.economics-scope")
                        .filter(has=page.locator("summary").filter(has_text=re.compile(r"^Turn ·")))
                        .first
                    )
                    open_disclosure(turn)
                    expect(turn.locator("dl")).to_be_visible()
                metrics.get_by_text("Supervisor dimensions over time", exact=True).click()
                timeline = metrics.get_by_role("region", name="Supervisor longitudinal dimensions")
                if economics["supervisor_timeline"]:
                    scope = timeline.locator("details.economics-scope").first
                    open_disclosure(scope)
                    expect(scope.locator("figure.economics-chart")).to_have_count(5)
                else:
                    expect(timeline).to_contain_text("No recorded Supervisor assessments.")
                metrics.get_by_text("Research advisory", exact=True).click()
                expect(metrics.get_by_role("region", name="Research advisory")).to_contain_text(
                    "Advisory only — no automatic stop"
                )
                for width in (1440, 390, 320):
                    page.set_viewport_size({"width": width, "height": 900})
                    for disclosure in disclosures:
                        expect(disclosure).to_have_attribute("open", "")
                        expect(disclosure).to_be_visible()
                        assert disclosure.evaluate(
                            "el => el.getBoundingClientRect().width <= innerWidth + 1"
                        ), f"Disclosure exceeds viewport at {width}px"
                    assert page.evaluate(
                        "document.documentElement.scrollWidth <= innerWidth + 1"
                    ), f"Page overflow at {width}px"
                # Toggle only Diagnostics and prove the other two states survive.
                summary = diagnostics.locator(":scope > summary")
                summary.focus()
                summary.press("Enter")
                expect(diagnostics).not_to_have_attribute("open", "")
                expect(obligations_group).to_have_attribute("open", "")
                expect(source_group).to_have_attribute("open", "")
                expect(metrics).to_have_attribute("open", "")
                open_disclosure(diagnostics)
                # Idle title collapse must reset hidden native and controlled
                # descendants, not merely hide their enclosing pane.
                page.set_viewport_size({"width": 1440, "height": 900})
                workspace = page.locator("#workspace-content")
                title = page.get_by_role("button", name="Toggle all project sections")
                headings = [
                    workspace.locator(f"#{name} .workspace-section-disclosure")
                    for name in (
                        "project-pane-heading",
                        "pool-heading",
                        "sessions-heading",
                        "papers-heading",
                    )
                ]
                for heading in headings:
                    if heading.get_attribute("aria-expanded") == "false":
                        heading.click()
                    expect(heading).to_have_attribute("aria-expanded", "true")
                understanding = workspace.locator("details.current-understanding")
                open_disclosure(understanding)
                for _ in range(2):
                    picker = obligations_group.get_by_role("combobox", name="Status", exact=True)
                    expect(picker).to_be_visible()
                    picker.click()
                    popup = page.get_by_role("listbox", name="Status", exact=True)
                    expect(popup).to_be_visible()
                    # Invoke the real title control without pointerdown, proving
                    # reset closes the manual top-layer popup independently.
                    title.evaluate("el => el.click()")
                    expect(popup).to_have_count(0)
                    for heading in headings:
                        expect(heading).to_have_attribute("aria-expanded", "false")
                    expect(workspace.locator("details[open]")).to_have_count(0)
                    # A second title click retains the existing Project-only
                    # reveal; descendants must not be restored from storage.
                    title.click()
                    expect(headings[0]).to_have_attribute("aria-expanded", "true")
                    for heading in headings[1:]:
                        expect(heading).to_have_attribute("aria-expanded", "false")
                    project_fields = workspace.locator(
                        "#project-pane-content .sigma-subsection-toggle"
                    )
                    assert project_fields.count() >= 4
                    expect(
                        workspace.locator(
                            "#project-pane-content .sigma-subsection-toggle[aria-expanded='true']"
                        )
                    ).to_have_count(0)
                    project_fields.first.click()
                    expect(project_fields.first).to_have_attribute("aria-expanded", "true")
                    headings[1].click()
                    strategy = workspace.locator(
                        ".strategy-row [aria-controls^='strategy-content-']"
                    ).first
                    expect(strategy).to_have_attribute("aria-expanded", "false")
                    strategy.click()
                    expect(strategy).to_have_attribute("aria-expanded", "true")
                    headings[2].click()
                    expect(header).to_have_attribute("aria-expanded", "false")
                    expect(understanding).not_to_have_attribute("open", "")
                    open_disclosure(understanding)
                    header.click()
                    expect(header).to_have_attribute("aria-expanded", "true")
                    expect(outcome.locator("details[open]")).to_have_count(0)
                    for group, region in (
                        (obligations_group, "Obligations"),
                        (source_group, "Source quality"),
                    ):
                        expect(group).to_have_count(1)
                        expect(group).not_to_have_attribute("open", "")
                        open_disclosure(group, ready=group.get_by_role("region", name=region))
                        child = group.locator("details").first
                        if child.count():
                            open_disclosure(child)
                            for nested in child.locator(":scope > div > details").all():
                                expect(nested).not_to_have_attribute("open", "")
                                open_disclosure(nested)
                    open_disclosure(outcome.locator(".outcome-conclusion"))
                    open_disclosure(diagnostics)
                    expect(metrics).not_to_have_attribute("open", "")
                    open_disclosure(metrics)
                    # Expand each visible new diagnostic/measurement group and
                    # its actual available nested records, then reset again.
                    groups = diagnostics.locator("details.diagnostic-group")
                    assert groups.count() >= 3
                    for group in groups.all():
                        expect(group).not_to_have_attribute("open", "")
                        open_disclosure(group)
                    peers = metrics.locator(".research-economics > details")
                    expect(peers).to_have_count(5)
                    assert peers.locator(":scope > summary").all_inner_texts() == [
                        "Operational",
                        "Research quality",
                        "Token usage",
                        "Supervisor dimensions over time",
                        "Research advisory",
                    ]
                    for peer in peers.all():
                        expect(peer).not_to_have_attribute("open", "")
                        open_disclosure(peer)
                    breakdown = metrics.locator("details.economics-group").filter(
                        has=page.get_by_text("Usage breakdown", exact=True)
                    )
                    expect(breakdown).to_have_count(1)
                    expect(breakdown).not_to_have_attribute("open", "")
                    open_disclosure(breakdown)
                    scopes = metrics.locator("details.economics-scope")
                    for index in range(scopes.count()):
                        scope = scopes.nth(index)
                        if scope.is_visible():
                            expect(scope).not_to_have_attribute("open", "")
                            open_disclosure(scope)
                    for record in metrics.locator("details.economics-slot").all():
                        if record.is_visible():
                            expect(record).not_to_have_attribute("open", "")
                            open_disclosure(record)
                    headings[3].click()
                    expect(
                        workspace.locator(
                            "#papers-pane-content .saved-paper-expand[aria-expanded='true']"
                        )
                    ).to_have_count(0)
                # A real rendered paper card is required, not a vacuous
                # zero-count assertion. Its read-only listing is a controlled
                # browser fixture; research/knowledge data still use real API.
                paper = workspace.locator("[data-paper-id='collapse-fixture'] .saved-paper-expand")
                expect(paper).to_have_count(1)
                paper.click()
                expect(paper).to_have_attribute("aria-expanded", "true")
                legacy_card = workspace.locator("[data-paper-id='collapse-fixture']")
                expect(legacy_card.locator('[data-paper-step="Score"]')).to_be_visible()
                for step in ("Editorial Revision", "Proofread"):
                    item = legacy_card.locator(f'[data-paper-step="{step}"]')
                    expect(item.get_by_text("Skipped.", exact=True)).to_be_visible()
                    restart_action = item.get_by_role(
                        "button", name=f"Restart paper at step {step}", exact=True
                    )
                    expect(restart_action).to_be_enabled()
                    expect(restart_action).to_have_attribute(
                        "data-tooltip", f"Restart paper at step {step}"
                    )
                opted_out = workspace.locator("[data-paper-id='no-auto-score-fixture']")
                opted_out.locator(".saved-paper-expand").click()
                expect(opted_out.locator('[data-paper-step="Score"]')).to_have_count(0)
                expect(opted_out.locator('[data-paper-step="Finish"]')).to_contain_text("Finished")
                expect(opted_out.get_by_role("button", name="No score", exact=True)).to_be_enabled()
                expect(
                    page.get_by_role("button", name="Include in paper", exact=True)
                ).to_have_count(0)
                paper_settings = opted_out.get_by_role(
                    "button", name=re.compile(r"Paper \d+ settings")
                )
                paper_settings.click()
                settings = page.get_by_role("dialog", name="Paper Settings")
                expect(
                    settings.get_by_text("Paper generation can be restarted from various steps.")
                ).to_be_visible()
                expect(settings).to_be_visible()
                geometry = settings.evaluate(
                    """el => {
                        const r = el.getBoundingClientRect();
                        return {x: r.x, y: r.y, width: r.width, height: r.height,
                            viewportWidth: innerWidth, viewportHeight: innerHeight};
                    }"""
                )
                assert (
                    abs(geometry["x"] + geometry["width"] / 2 - geometry["viewportWidth"] / 2) < 2
                ), geometry
                assert (
                    abs(geometry["y"] + geometry["height"] / 2 - geometry["viewportHeight"] / 2) < 2
                ), geometry
                assert abs(geometry["width"] - min(560, geometry["viewportWidth"] - 32)) < 2, (
                    geometry
                )
                expect(paper_settings).to_have_css("width", "28px")
                expect(paper_settings).to_have_css("height", "28px")
                expect(paper_settings.locator("svg")).to_have_css("width", "20px")
                expect(settings.get_by_role("heading")).to_have_text(
                    ["Paper Settings", "Include", "Assessment"]
                )
                include_group = settings.get_by_role("group", name="Include", exact=True)
                expect(include_group.locator("label")).to_have_text(
                    [
                        "Figures and tables",
                        "Claim details",
                        "Research issues and limitations",
                        "Research excerpts",
                        "Paper-generation diagnostics",
                    ]
                )
                expect(settings.get_by_role("combobox", name="Publication style")).to_have_text(
                    "Academic"
                )
                expect(settings.get_by_role("combobox", name="Editorial attention")).to_be_enabled()
                expect(
                    settings.get_by_role("checkbox", name="Automatically score paper")
                ).not_to_be_checked()
                for heading in settings.locator(".paper-options-heading").all():
                    expect(heading).to_have_css("border-bottom-style", "solid")
                page.get_by_role("button", name="Close Paper Settings").click()
                expect(paper_settings).to_be_focused()
                expect(opted_out.locator('[data-paper-step="Score"]')).to_have_count(0)
                title.click()
                expect(headings[3]).to_have_attribute("aria-expanded", "false")
                headings[3].click()
                expect(paper).to_have_attribute("aria-expanded", "false")
                # Close all four panes manually, leaving the Project field state
                # intact, then use the title's all-closed -> Project reveal path.
                for heading in headings:
                    if heading.get_attribute("aria-expanded") == "false":
                        heading.click()
                field = workspace.locator("#project-pane-content .sigma-subsection-toggle").first
                if field.get_attribute("aria-expanded") == "false":
                    field.click()
                expect(field).to_have_attribute("aria-expanded", "true")
                for heading in headings:
                    if heading.get_attribute("aria-expanded") == "true":
                        heading.click()
                    expect(heading).to_have_attribute("aria-expanded", "false")
                title.click()
                expect(headings[0]).to_have_attribute("aria-expanded", "true")
                expect(field).to_have_attribute("aria-expanded", "false")
                # Synthetic diagnostic projection only: exercise both bases
                # without changing the archive or fabricating backend evidence.
                basis = "recorded_native_projection_not_raw_wire_replay"
                compression_view = {
                    **saved_view,
                    "outcome": {
                        **saved_view["outcome"],
                        "metrics": {
                            **saved_view["outcome"]["metrics"],
                            "economics": {
                                **economics,
                                "context_optimization": {
                                    "version": 1,
                                    "config": {"version": 3, "compression": True},
                                    "measured_attempts": 1,
                                    "identified_role_attempts": 2,
                                    "coverage_complete": False,
                                    "baseline_context_bytes": 800,
                                    "final_context_bytes": 700,
                                    "saved_context_bytes": 100,
                                    "saved_request_bytes": 80,
                                    "recorded_projection": {
                                        "basis": basis,
                                        "attempts": 1,
                                        "baseline_context_bytes": 500,
                                        "final_context_bytes": 300,
                                        "saved_context_bytes": 200,
                                        "applied_attempts": 1,
                                        "fallback_attempts": 0,
                                    },
                                },
                                "attempts": [
                                    {
                                        "role": "investigator",
                                        "cycle": 1,
                                        "context_optimization": {
                                            "status": "applied",
                                            "saved_context_bytes": 100,
                                        },
                                    },
                                    {
                                        "role": "skeptic",
                                        "cycle": 1,
                                        "recorded_context_optimization": {
                                            "basis": basis,
                                            "status": "applied",
                                            "saved_context_bytes": 200,
                                        },
                                    },
                                ],
                            },
                        },
                    },
                }
                session_list = "**/api/projects/research-sessions?*"
                page.route(
                    session_list,
                    lambda route: route.fulfill(json={"sessions": [compression_view]}),
                )
                page.goto(url)
                if header.get_attribute("aria-expanded") != "true":
                    header.click()
                if hint.is_visible():
                    hint.get_by_role("button", name="Advanced Outcome").click()
                open_disclosure(diagnostics)
                compression = diagnostics.locator("details.diagnostic-group").filter(
                    has=page.get_by_text("Context compression", exact=True)
                )
                open_disclosure(compression)
                expect(compression).to_contain_text(
                    "1 of 2 identified role attempts measured (partial coverage)"
                )
                expect(compression).to_contain_text("Saved: 100 bytes")
                expect(compression).to_contain_text("Serialized request bytes saved: 80")
                expect(compression).to_contain_text("Local token estimate unavailable")
                recorded = compression.get_by_test_id("recorded-compression-projection")
                expect(recorded).to_contain_text(
                    "Recorded compression projection (not independently verified)"
                )
                expect(recorded).to_contain_text("Recorded reduction: 200 context bytes")
                expect(recorded).to_contain_text("Skeptic · Pair 1 · Applied")
                expect(recorded).to_contain_text(
                    "do not count toward verified coverage, request or token savings, or billing"
                )
                expect(compression).not_to_contain_text("Saved: 300 bytes")
                page.unroute(session_list)
                # Synthetic warning presentation only: intercept the read response,
                # preserving the original saved session and all backend/provider guards.
                warning_sources = [
                    {
                        "id": "warning-a",
                        "status": "unavailable",
                        "url": "https://example.org/a",
                        "reason": "http_403",
                    },
                    {
                        "id": "warning-b",
                        "status": "unavailable",
                        "url": "https://example.org/b",
                        "reason": "http_403",
                    },
                    {
                        "id": "warning-c",
                        "status": "unavailable",
                        "url": "https://example.org/c",
                        "reason": "timeout",
                    },
                ]
                warning_session = dict(
                    saved_view,
                    supplied_evidence_compilation={
                        "status": "completed",
                        "sources": warning_sources,
                    },
                    outcome={
                        **saved_view["outcome"],
                        "metrics": {
                            **saved_view["outcome"]["metrics"],
                            "economics": None,
                        },
                    },
                    scheduler_version=2,
                    cycle=6,
                    cycle_limit=8,
                    calls_used=59,
                    protocol_completed_calls=39,
                    protocol_slot_progress={
                        "accepted": 36,
                        "skipped": 4,
                        "failed": 0,
                        "cancelled": 0,
                        "in_progress": 0,
                        "unstarted": 8,
                        "unknown": 0,
                        "target": 48,
                        "resolved": 40,
                    },
                    protocol_attempt_progress={
                        "role_attempts": 39,
                        "failed_role_attempts": 2,
                        "interrupted_role_attempts": 1,
                        "unknown_role_attempts": 1,
                        "supervisor_attempts": 18,
                        "auxiliary_attempts": 2,
                        "reference_compiler_attempts": 1,
                        "unrecorded_attempts": 0,
                        "inventory_complete": True,
                    },
                )
                page.route(
                    "**/api/projects/research-sessions?*",
                    lambda route: route.fulfill(json={"sessions": [warning_session]}),
                )
                page.goto(url)
                # The finite role roster is authoritative even when a legacy
                # attempt-derived completed count disagrees.
                expect(row.locator(".session-progress-inline").first).to_contain_text(
                    "40/48 resolved role slots · 36 completed agent calls · 4 skipped · 8 unstarted"
                )
                expect(row.locator(".session-progress-inline").first).to_contain_text(
                    "39 role attempts · 18 Supervisor attempts · 2 other auxiliary attempts"
                )
                expect(row.locator(".session-progress-inline").first).to_contain_text(
                    "1 reference compiler attempts (outside session call count)"
                )
                expect(row.locator(".session-progress-inline").first).to_contain_text(
                    "Role attempt status: 2 failed, 1 interrupted"
                )
                expect(row.locator(".session-progress-inline").first).to_contain_text(
                    "Role dispatch knowledge: 1 unknown (may overlap status)"
                )
                expect(row.locator(".session-progress-inline").first).not_to_contain_text(
                    "Attempt inventory incomplete"
                )
                if header.get_attribute("aria-expanded") != "true":
                    header.click()
                open_disclosure(metrics)
                historical = metrics.locator(".research-economics > details")
                expect(historical).to_have_count(5)
                assert historical.locator(":scope > summary").all_inner_texts() == [
                    "Operational",
                    "Research quality",
                    "Token usage",
                    "Supervisor dimensions over time",
                    "Research advisory",
                ]
                expect(metrics.locator(".research-economics > details[open]")).to_have_count(0)
                for peer in historical.all()[2:]:
                    open_disclosure(peer)
                    expect(
                        peer.get_by_text(re.compile("unavailable for this session"))
                    ).to_be_visible()
                metrics.locator(":scope > summary").click()
                warnings = row.locator(".session-source-warning-group")
                toggle = warnings.get_by_role("button", name="Source Material Warnings (3)")
                expect(toggle).to_be_visible()
                expect(toggle).to_have_attribute("aria-expanded", "false")
                expect(toggle).to_have_attribute("data-tooltip", "Expand source warnings")
                expect(warnings).to_contain_text("HTTP 403: 2 · timeout: 1")
                expect(warnings.locator(".session-source-warning:visible")).to_have_count(0)
                toggle.focus()
                toggle.press("Enter")
                expect(toggle).to_have_attribute("aria-expanded", "true")
                expect(toggle).to_have_attribute("data-tooltip", "Collapse source warnings")
                expect(warnings.locator(".session-source-warning:visible")).to_have_count(3)
                for source in warning_sources:
                    card = warnings.locator(".session-source-warning").filter(
                        has_text=source["url"]
                    )
                    expect(card).to_contain_text(source["reason"])
                    expect(card.get_by_role("link", name="Source Material")).to_be_visible()
                    expect(card).to_contain_text(
                        "This session can continue without the unavailable source."
                    )
                page.set_viewport_size({"width": 320, "height": 844})
                assert warnings.evaluate("el => el.getBoundingClientRect().width <= innerWidth + 1")
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
                toggle.press("Space")
                expect(toggle).to_have_attribute("aria-expanded", "false")
                expect(warnings.locator(".session-source-warning:visible")).to_have_count(0)
                toggle.press("Enter")
                warnings.locator(".session-source-warning").filter(
                    has_text=warning_sources[0]["url"]
                ).get_by_role("button", name=re.compile("Dismiss source warning")).click()
                expect(
                    warnings.get_by_role("button", name="Source Material Warnings (2)")
                ).to_be_visible()
                expect(warnings).to_contain_text("HTTP 403: 1 · timeout: 1")
                page.reload()
                toggle = warnings.get_by_role("button", name="Source Material Warnings (2)")
                expect(toggle).to_have_attribute("aria-expanded", "false")
                toggle.click()
                expect(warnings.locator(".session-source-warning")).to_have_count(2)
                expect(warnings).not_to_contain_text(warning_sources[0]["url"])
                # Project-wide collapse also resets this controlled disclosure.
                title.click()
                expect(headings[2]).to_have_attribute("aria-expanded", "false")
                headings[2].click()
                expect(toggle).to_have_attribute("aria-expanded", "false")
                toggle.click()
                warnings.locator(".session-source-warning").filter(
                    has_text=warning_sources[1]["url"]
                ).get_by_role("button", name=re.compile("Dismiss source warning")).click()
                expect(warnings.locator(".session-source-warning-summary")).to_have_count(0)
                expect(warnings.locator(".session-source-warning:visible")).to_have_count(1)
                expect(warnings.locator(".session-source-warning")).to_contain_text(
                    "https://example.org/c"
                )
                # A second session uses its own warning keys. Active updates arrive
                # through the actual read-only polling endpoint, not a reload.
                active_id = "a54b45fc-27e2-4446-a41e-92368f856260"
                stamp = saved_view["updated_at"]

                def source_failure(sequence, message):
                    return {
                        "sequence": sequence,
                        "kind": "source_material.source_failed",
                        "timestamp": stamp,
                        "message": message,
                    }

                first_failure = source_failure(1, "https://example.org/active-a (http_403)")
                second_failure = source_failure(2, "https://example.org/active-b (timeout)")
                active_warning_session = dict(
                    saved_view,
                    id=active_id,
                    project_id=archived["project"]["id"],
                    strategy_ids=[
                        *saved_view.get("strategy_ids", []),
                        "alpha",
                        "beta",
                        "ordinary",
                        "budget",
                        "objective",
                        "unlimited",
                        "parked",
                        *[f"burst-{index}" for index in range(7)],
                    ],
                    session_number=saved_view["session_number"] + 1,
                    status="running",
                    scheduler_version=2,
                    cycle=6,
                    cycle_limit=8,
                    calls_used=57,
                    protocol_completed_calls=None,
                    protocol_slot_progress=None,
                    protocol_attempt_progress={
                        "role_attempts": 37,
                        "failed_role_attempts": 1,
                        "interrupted_role_attempts": 1,
                        "unknown_role_attempts": 1,
                        "supervisor_attempts": 17,
                        "auxiliary_attempts": 0,
                        "reference_compiler_attempts": 1,
                        "unrecorded_attempts": 3,
                        "inventory_complete": False,
                    },
                    supplied_evidence_compilation={"status": "retrieving"},
                    events=[first_failure, second_failure, first_failure],
                )
                page.unroute("**/api/projects/research-sessions?*")
                page.route(
                    "**/api/projects/research-sessions?*",
                    lambda route: route.fulfill(
                        json={"sessions": [warning_session, active_warning_session]}
                    ),
                )
                page.route(
                    f"**/api/projects/research-sessions/{active_id}?*",
                    lambda route: route.fulfill(json=active_warning_session),
                )
                page.goto(url)
                active_row = page.locator(f'li[data-session-id="{active_id}"]')
                active_progress = active_row.locator(".session-progress-inline").first
                expect(active_progress).to_contain_text("Role-slot accounting unavailable")
                expect(active_progress).to_contain_text("Attempt inventory incomplete")
                expect(active_progress).to_contain_text(
                    "Recorded: 37 role attempts · 17 Supervisor attempts · 0 other auxiliary attempts"
                )
                expect(active_progress).to_contain_text(
                    "1 reference compiler attempts (outside session call count)"
                )
                expect(active_progress).to_contain_text(
                    "Recorded role attempt status: 1 failed, 1 interrupted"
                )
                expect(active_progress).to_contain_text(
                    "Recorded role dispatch knowledge: 1 unknown (may overlap status)"
                )
                expect(active_progress).to_contain_text("3 unrecorded session attempts")
                expect(active_progress).not_to_contain_text("completed agent calls")
                active_warnings = active_row.locator(".session-source-warning-group")
                active_toggle = active_warnings.get_by_role(
                    "button", name="Source Material Warnings (2)"
                )
                expect(active_toggle).to_be_visible()
                expect(warnings.locator(".session-source-warning")).to_have_count(1)
                active_toggle.click()
                expect(active_warnings.locator(".session-source-warning:visible")).to_have_count(2)
                expect(active_warnings).to_contain_text("Then Resume.")
                active_warning_session["events"].append(
                    source_failure(3, "https://example.org/active-c (http_403)")
                )
                active_toggle = active_warnings.get_by_role(
                    "button", name="Source Material Warnings (3)"
                )
                expect(active_toggle).to_have_attribute("aria-expanded", "true", timeout=15000)
                expect(active_warnings.locator(".session-source-warning:visible")).to_have_count(3)
                expect(active_warnings).to_contain_text("HTTP 403: 2")
                active_warnings.locator(".session-source-warning").filter(
                    has_text="https://example.org/active-a"
                ).get_by_role("button", name=re.compile("Dismiss source warning")).click()
                active_toggle = active_warnings.get_by_role(
                    "button", name="Source Material Warnings (2)"
                )
                expect(active_toggle).to_have_attribute("aria-expanded", "true")
                # A subsequent real poll with the same events must not
                # resurrect the dismissed notice or duplicate either survivor.
                with page.expect_response(
                    lambda response: f"/research-sessions/{active_id}?" in response.url,
                    timeout=15000,
                ):
                    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                expect(active_warnings.locator(".session-source-warning:visible")).to_have_count(2)
                expect(active_warnings).not_to_contain_text("https://example.org/active-a")
                expect(warnings.locator(".session-source-warning")).to_have_count(1)
                active_warning_session["events"].extend(
                    [
                        {
                            "sequence": 4,
                            "kind": "source_material.selection_refreshed",
                            "timestamp": stamp,
                            "message": "Refresh synthetic source selection",
                        },
                        source_failure(5, "https://example.org/active-d (http_404)"),
                    ]
                )
                expect(active_warnings.locator(".session-source-warning:visible")).to_have_count(
                    1, timeout=15000
                )
                expect(active_warnings).to_contain_text("https://example.org/active-d")
                expect(active_warnings).not_to_contain_text("https://example.org/active-a")
                expect(warnings.locator(".session-source-warning")).to_have_count(1)

                # Typed transitions arrive while a sibling remains active.
                # No provider or scheduler is invoked by the browser.
                def exhaustion(sequence, strategy_id, title, **changes):
                    return {
                        "sequence": sequence,
                        "timestamp": stamp,
                        "kind": "iteration.exhausted",
                        "message": "Recorded scientific decision.",
                        "scientific_exhaustion": {
                            "strategy_id": strategy_id,
                            "strategy_title": title,
                            "completed_turns": 2,
                            "configured_turn_limit": 8,
                            "reason_code": "exhausted",
                            "reason": (
                                "No feasible next opportunity; saved research remains unverified."
                            ),
                            **changes,
                        },
                    }

                scientific = page.locator('.request-toast[data-kind="warning"]')
                history = active_row.locator(".session-scientific-exhaustion-history")
                expect(scientific).to_have_count(0)
                active_warning_session["events"].extend(
                    [
                        exhaustion(20, "alpha", "Alpha strategy"),
                        exhaustion(21, "beta", "Beta strategy"),
                        exhaustion(22, "ordinary", "Ordinary limit", completed_turns=8),
                        exhaustion(23, "budget", "Budget stop", reason_code="budget_exhausted"),
                        exhaustion(
                            24, "objective", "Objective reported", reason_code="objective_reported"
                        ),
                        exhaustion(25, "unlimited", "Unlimited", configured_turn_limit=None),
                        {
                            **exhaustion(26, "parked", "Evidence parked"),
                            "kind": "iteration.parked",
                        },
                    ]
                )
                expect(scientific).to_have_count(2, timeout=15000)
                expect(history.locator("li")).to_have_count(2)
                expect(history).to_contain_text("Alpha strategy · 2 of 8 completed turns")
                expect(history).to_contain_text("Beta strategy · 2 of 8 completed turns")
                alpha_toast = scientific.filter(has_text="Alpha strategy")
                expect(alpha_toast).to_contain_text("Scientific exhaustion")
                expect(alpha_toast).to_contain_text("No feasible next opportunity")
                alpha_toast.get_by_role(
                    "button", name="Dismiss scientific exhaustion warning"
                ).click()
                expect(alpha_toast).to_have_count(0, timeout=5000)
                with page.expect_response(
                    lambda response: f"/research-sessions/{active_id}?" in response.url,
                    timeout=15000,
                ):
                    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
                expect(scientific).to_have_count(1)
                expect(history.locator("li")).to_have_count(2)
                active_warning_session["cycle_limit"] = 12
                page.reload()
                expect(history.locator("li")).to_have_count(2)
                expect(history).to_contain_text("2 of 8 completed turns")
                expect(scientific).to_have_count(0)
                # A distinct later transition is a new notification.
                active_warning_session["events"].append(
                    exhaustion(27, "alpha", "Alpha strategy", completed_turns=4)
                )
                expect(scientific).to_have_count(1, timeout=15000)
                expect(scientific).to_contain_text("4 of 8 completed turns")
                expect(history.locator("li")).to_have_count(3)
                # Eight simultaneous distinct pending/visible warnings cannot
                # all fit in the existing five-warning stack. Reload before
                # the queued entries show, then verify only those are restored.
                active_warning_session["events"].extend(
                    exhaustion(30 + index, f"burst-{index}", f"Burst strategy {index}")
                    for index in range(7)
                )
                expect(history.locator("li")).to_have_count(10, timeout=15000)
                expect(scientific).to_have_count(5)
                visible_before = scientific.all_inner_texts()
                page.reload()
                expect(history.locator("li")).to_have_count(10)
                expect(scientific).to_have_count(3, timeout=15000)
                visible_after = scientific.all_inner_texts()
                assert not set(visible_before) & set(visible_after)
                assert all("Burst strategy" in text for text in visible_after)
                page.reload()
                expect(history.locator("li")).to_have_count(10)
                expect(scientific).to_have_count(0)
                # Synthetic paper rows are read-only fixtures, never dispatched.
                for index, status in enumerate(("active", "queued", "interrupted"), start=3):
                    run_id = f"{index:032x}"
                    paper_settings_runs.append(
                        {
                            "run_id": run_id,
                            "number": index,
                            "creator_email": "fixture@example.test",
                            "model": "gpt-6",
                            "thinking": "high",
                            "created_at": 1767225600,
                            "status": status,
                            "can_control": True,
                            "can_resume": status == "interrupted",
                            "progress": {
                                "run_id": run_id,
                                "status": status,
                                "stage": (
                                    "pdf_check"
                                    if status == "active"
                                    else "queued"
                                    if status == "queued"
                                    else "writing"
                                ),
                                "current": 2 if status == "active" else None,
                                "total": 3 if status == "active" else None,
                                "detail": (
                                    "Checking PDF; correcting layout warnings in TeX"
                                    if status == "active"
                                    else None
                                ),
                                "started_at": "2026-01-01T00:00:00Z",
                                "updated_at": "2026-01-01T00:00:00Z",
                                "elapsed_seconds": 0,
                                "admitted_settings": {
                                    "publication_style": "academic",
                                    "editorial_attention": "local",
                                    "include_diagrams": True,
                                    "automatically_score_paper": False,
                                },
                            },
                        }
                    )
                page.reload()
                papers_heading = page.get_by_role("button", name="Papers", exact=True)
                expect(papers_heading).to_be_visible()
                if papers_heading.get_attribute("aria-expanded") == "false":
                    papers_heading.click()
                for index, editable in ((3, False), (4, False), (5, True)):
                    action = page.get_by_role("button", name=f"Paper {index} settings")
                    expect(action).to_be_visible()
                    action.click()
                    modal = page.get_by_role("dialog", name="Paper Settings")
                    attention = modal.get_by_role("combobox", name="Editorial attention")
                    expect(attention).to_have_text("Local")
                    if editable:
                        expect(attention).to_be_enabled()
                    else:
                        expect(attention).to_be_disabled()
                    page.keyboard.press("Escape")
                    expect(modal).to_have_count(0)
                pdf_row = page.locator(f'[data-paper-run="{3:032x}"]')
                expect(pdf_row).to_be_visible()
                disclosure = pdf_row.locator(".saved-paper-expand")
                if disclosure.get_attribute("aria-expanded") == "false":
                    disclosure.click()
                pdf_step = pdf_row.locator('[data-paper-step="Generate PDF"]')
                expect(pdf_step).to_contain_text("Generating PDF")
                expect(pdf_step.locator(".paper-activity-line")).to_have_text(
                    re.compile(r"^Pass 2 of 3 · \d+[sm]$")
                )
                expect(pdf_row).not_to_contain_text("correcting layout warnings")
                expect(pdf_row).not_to_contain_text("Checking PDF;")
                # Deletion acknowledgement is controlled; never modify the archived fixture.
                # Failure keeps the same row, while success uses the toast's exit timing.
                deletion_attempts = {"paper": 0, "session": 0}

                def delete_fixture(route, kind):
                    if route.request.method != "DELETE":
                        route.fallback()
                        return
                    deletion_attempts[kind] += 1
                    if deletion_attempts[kind] == 1:
                        route.fulfill(status=403, json={"error": "Fixture removal denied"})
                    else:
                        route.fulfill(
                            json={"removed": True, "session_number": session["session_number"]}
                        )

                page.route(
                    "**/api/projects/papers/no-auto-score-fixture?*",
                    lambda route: delete_fixture(route, "paper"),
                )
                page.route(
                    f"**/api/projects/research-sessions/{session['id']}",
                    lambda route: delete_fixture(route, "session"),
                )
                for kind, target, remove_name in (
                    (
                        "paper",
                        page.locator("[data-paper-id='no-auto-score-fixture']"),
                        re.compile(r"^Remove Paper 2$"),
                    ),
                    (
                        "session",
                        page.locator(f'li[data-session-id="{session["id"]}"]'),
                        re.compile(r"^Remove Session \d+$"),
                    ),
                ):
                    expect(target).to_be_visible()
                    remove = target.get_by_role("button", name=remove_name)
                    remove.click()
                    target.get_by_role("button", name="Confirm", exact=True).click()
                    expect(target).to_be_visible()
                    expect(target).not_to_have_attribute("data-removal-pending", "true")
                    expect(target).not_to_have_attribute("data-removal-phase", "exiting")
                    assert deletion_attempts[kind] == 1
                    remove.click()
                    target.get_by_role("button", name="Confirm", exact=True).click()
                    expect(target).to_have_attribute("data-removal-phase", "exiting")
                    animation = target.evaluate(
                        """el => el.getAnimations().map(a => ({
                            duration: a.effect.getTiming().duration,
                            easing: a.effect.getTiming().easing
                        }))"""
                    )
                    assert {"duration": 960, "easing": "ease"} in animation, animation
                    expect(target).to_have_count(0)
                    assert deletion_attempts[kind] == 2
                # Reduced motion removes an accepted row without any animated exit.
                page.emulate_media(reduced_motion="reduce")

                def reduced_motion_delete(route):
                    if route.request.method == "DELETE":
                        route.fulfill(json={"removed": True})
                    else:
                        route.fallback()

                page.route(
                    "**/api/projects/papers/collapse-fixture?*",
                    reduced_motion_delete,
                )
                reduced_row = page.locator("[data-paper-id='collapse-fixture']")
                expect(reduced_row).to_be_visible()
                reduced_row.evaluate(
                    """el => {
                      const observer = new MutationObserver(() => {
                        if (el.dataset.removalPhase === 'exiting')
                          window.__reducedMotionExit = true;
                      });
                      observer.observe(el, {attributes: true});
                    }"""
                )
                reduced_row.get_by_role("button", name="Remove Paper 1").click()
                reduced_row.get_by_role("button", name="Confirm", exact=True).click()
                expect(reduced_row).to_have_count(0)
                assert page.evaluate("window.__reducedMotionExit ?? false") is False
                assert session_file.read_bytes() == baseline, "Disclosure mutated saved session"
                assert not prohibited, prohibited
                assert not errors, errors
                browser.close()
        finally:
            for process in (ui, api):
                if process is not None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
    print("PASS combined project knowledge, diagnostics and metrics; ordinary return preserved")


if __name__ == "__main__":
    main()
