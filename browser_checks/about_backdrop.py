"""Real Chrome About backdrop, focus and research architecture checks."""

import os

from playwright.sync_api import expect, sync_playwright

UI = os.environ.get("SIGMA_BROWSER_BASE_URL", "http://127.0.0.1:5187").rstrip("/")
SCREENSHOTS = os.environ.get("SIGMA_ABOUT_SCREENSHOT_DIR", "/tmp")


def wait_for_saved_disclosure(page, section: str, opened: bool) -> None:
    # The native toggle event is asynchronous; wait before closing/unmounting.
    page.wait_for_function(
        "([section, opened]) => JSON.parse(localStorage.getItem("
        "'sigma.aboutDisclosureState.v1') || '{}')[section] === opened",
        arg=[section, opened],
    )


def check_home_beam(page) -> None:
    """Exercise the actual Home renderer and retain real Chromium evidence."""
    shell = page.locator(".home-shell")
    layer = shell.locator(".home-atmosphere > div")
    canvas = layer.locator(":scope > canvas")
    chart = layer.locator(":scope > div").first.locator("canvas[width='84']")
    opener = page.get_by_role("button", name="About SIGMA", exact=True)
    expect(canvas).to_have_count(1)
    expect(chart).to_have_count(1)
    expect(shell.locator(".home-slogan")).to_have_attribute("src", "/sigma-slogan-lettering.svg")
    page.wait_for_function("() => document.querySelector('.home-slogan').naturalWidth > 0")

    def source_point():
        # Use the actual cover transform and choose an unobstructed zero on the
        # critical line. Account/project controls are deliberately not hit targets.
        return page.evaluate(
            """() => {
                const bounds = document.querySelector('.home-atmosphere').getBoundingClientRect();
                const scale = Math.max(bounds.width / 1536, bounds.height / 1024);
                const offset = (bounds.width - 1536 * scale) / 2;
                const excluded = 'button,a,input,select,textarea,summary,dialog,'
                    + '[role="button"],[role="menu"],[role="dialog"],[contenteditable],'
                    + '.home-projects,.home-art-credit';
                const free = (x, y) => {
                    const target = document.elementFromPoint(x, y);
                    return target?.closest('.home-shell') && !target.closest(excluded);
                };
                for (const t of [14.134725141734694, -14.134725141734694,
                    21.022039638771555, -21.022039638771555, 25.01085758014569,
                    -25.01085758014569, -30.42487612585951]) {
                    const x = offset + 1195 * scale;
                    const y = (467.5 - 5 * t) * scale;
                    for (const dx of [-80, 80]) {
                        if (free(x, y) && free(x + dx, y)) return [x, y, x + dx, y];
                    }
                }
                throw new Error('No unobstructed critical-line source');
            }"""
        )

    page.emulate_media(reduced_motion="no-preference")
    for width, height in ((1440, 960), (1280, 800)):
        page.set_viewport_size({"width": width, "height": height})
        expect(canvas).to_be_visible()
        page.wait_for_function(
            """() => {
                const c = document.querySelector('.home-atmosphere > div > canvas');
                const dpr = Math.min(devicePixelRatio, 2);
                const m = c.getContext('2d').getTransform();
                const bounds = document.querySelector('.home-atmosphere').getBoundingClientRect();
                const scale = Math.max(bounds.width / 1536, bounds.height / 1024);
                return !document.hidden && !c.hidden && !document.querySelector('dialog[open]')
                    && c.width === Math.round(bounds.width * dpr)
                    && c.height === Math.round(bounds.height * dpr)
                    && Math.abs(m.a - scale * dpr) < .001
                    && Math.abs(m.e - (bounds.width - 1536 * scale) * .5 * dpr) < .001;
            }"""
        )
        x, y, aim_x, aim_y = source_point()
        page.mouse.move(aim_x, aim_y)
        page.mouse.move(x, y)
        page.screenshot(path=f"{SCREENSHOTS}/sigma-home-beam-hover-{width}.png")
        print(
            "Home source hover:",
            page.evaluate(
                """([x, y]) => ({
                    x, y, target: document.elementFromPoint(x, y)?.className,
                    cursor: document.querySelector('.home-shell').style.cursor,
                    hidden: document.hidden, reduced: matchMedia('(prefers-reduced-motion: reduce)').matches
                })""",
                [x, y],
            ),
            flush=True,
        )
        expect(shell).to_have_css("cursor", "pointer")
        page.mouse.down()
        page.mouse.move(aim_x, aim_y)
        expect(shell).to_have_css("cursor", "crosshair")
        # Wait for the real animation, not a substitute renderer.
        page.wait_for_function(
            """([x, y]) => {
                const c = document.querySelector('.home-atmosphere > div > canvas');
                const r = c.getBoundingClientRect();
                const px = Math.round((x - r.x) * c.width / r.width);
                const py = Math.round((y - r.y) * c.height / r.height);
                const data = c.getContext('2d').getImageData(px - 4, py - 4, 9, 9).data;
                return data.some((value, i) => i % 4 === 3 && value > 0);
            }""",
            arg=[(x + aim_x) / 2, y],
        )
        page.screenshot(path=f"{SCREENSHOTS}/sigma-home-beam-active-{width}.png")
        page.keyboard.press("Escape")
        expect(shell).to_have_css("cursor", "crosshair")
        page.mouse.up()
        expect(shell).not_to_have_css("cursor", "crosshair")
        page.mouse.click(x, y)
        page.mouse.move(aim_x, aim_y)
        expect(shell).not_to_have_css("cursor", "crosshair")

        opener.click()
        dialog = page.get_by_role("dialog", name="About SIGMA")
        expect(dialog).to_be_visible()
        page.mouse.move(x, y)
        expect(shell).not_to_have_css("cursor", "crosshair")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)

        page.emulate_media(reduced_motion="reduce")
        expect(canvas).to_have_attribute("hidden", "")
        expect(chart).to_be_visible()
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(aim_x, aim_y)
        expect(shell).not_to_have_css("cursor", "crosshair")
        page.mouse.up()
        page.screenshot(path=f"{SCREENSHOTS}/sigma-home-beam-reduced-{width}.png")
        page.emulate_media(reduced_motion="no-preference")
        expect(canvas).not_to_have_attribute("hidden", "")
        page.mouse.move(aim_x, aim_y)
        expect(shell).not_to_have_css("cursor", "crosshair")

    page.goto(UI + "/tos")
    expect(page.get_by_role("heading", name="Terms of Service")).to_be_visible()
    expect(canvas).to_have_count(0)
    page.goto(UI + "/")
    expect(canvas).to_have_count(1)
    expect(chart).to_have_count(1)
    print("PASS Home Beam 41: drag, release, resize, controls, reduced motion, navigation.")


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(
        executable_path=os.environ.get(
            "SIGMA_BROWSER_EXECUTABLE",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ),
        headless=True,
    )
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.route(
        "**/api/**",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body='{"enabled":false,"ready":true,"authenticated":true,"projects":[],"accounts":[],"status":"disconnected"}',
        ),
    )
    page.goto(UI + "/")
    check_home_beam(page)
    opener = page.get_by_role("button", name="About SIGMA", exact=True)
    opener.click()
    dialog = page.get_by_role("dialog", name="About SIGMA")
    expect(dialog).to_be_visible()
    page.mouse.click(1, 1)
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()

    for width, height in ((1440, 960), (390, 844), (320, 740)):
        page.set_viewport_size({"width": width, "height": height})
        opener.click()
        expect(dialog).to_be_visible()
        overview = dialog.locator('[data-about-section="researchArchitecture"]')
        expect(overview.locator("summary")).to_have_text("Research Information Architecture")
        expect(dialog.locator('[data-about-section="architecture"] summary')).to_have_text(
            "Multi-Agent Research Process"
        )
        expect(overview).not_to_have_attribute("open", "")
        overview.locator("summary").click()
        wait_for_saved_disclosure(page, "researchArchitecture", True)
        diagram = overview.get_by_role(
            "img", name="Research information architecture and evidence flow"
        )
        expect(diagram).to_be_visible()
        expect(diagram.locator("desc")).to_contain_text(
            "Their contributions return to the persistent record for possible later inquiry."
        )
        for label in (
            "Persistent Research",
            "Context Selection",
            "Bounded Research Session",
            "Investigator",
            "Skeptic",
            "Supervisor (optional)",
            "Current Understanding",
            "Research Paper",
            "Research Q/A",
            "ELI5",
            "Research Perspectives",
            "Save contributions",
        ):
            expect(diagram.locator("text").filter(has_text=label)).to_have_count(1)
        context_card = diagram.locator("g").filter(
            has=page.locator("text", has_text="Context Selection")
        )
        record_card = diagram.locator("g").filter(
            has=page.locator("text", has_text="Persistent Research")
        )
        assert float(context_card.locator("rect").get_attribute("x")) < float(
            record_card.locator("rect").get_attribute("x")
        )
        # These routes connect the record, context, participants, and grouped perspectives.
        for route in (
            "M258 175 H214",
            "M119 235 V270.5",
            "M93 498 V462.5",
            "M148 462.5 V498",
            "M214 428.5 H231 V218 H258",
            "M367 235 V270.5",
        ):
            expect(diagram.locator(f'path[d="{route}"][marker-end]')).to_have_count(1)
        perspectives = diagram.locator('[data-about-perspectives="true"]')
        expect(perspectives.locator("path[marker-end]")).to_have_count(0)
        expect(diagram.locator("path[marker-end]")).to_have_count(9)
        for label in ("Current Understanding", "Research Q/A", "Research Paper", "ELI5"):
            expect(perspectives.locator("text").filter(has_text=label)).to_have_count(1)
        expect(perspectives.locator('g[aria-hidden="true"]')).to_have_count(1)
        expect(overview).to_contain_text("not a new database or a collection of verified truths")
        expect(overview).to_contain_text("omitted evidence is not resolved or verified")
        expect(overview.locator("figcaption")).to_contain_text(
            "not a prescribed execution sequence"
        )
        expect(overview.locator("figcaption")).to_contain_text("architectural direction")
        expect(overview).to_contain_text("not unbounded autonomous self-direction")
        expect(overview).to_contain_text("subject to human review")
        expect(overview.locator("button, a, input")).to_have_count(0)
        expect(dialog.locator(".about-provenance-disclosure summary")).to_have_text(
            "Vision for Investigation Provenance"
        )
        scrollport = overview.locator(".about-provenance-diagram-scroll")
        expect(scrollport).to_have_attribute("tabindex", "0")
        metrics = scrollport.evaluate("e => ({scroll: e.scrollWidth, client: e.clientWidth})")
        if width > 600:
            assert metrics["scroll"] <= metrics["client"] + 1, metrics
        else:
            assert metrics["scroll"] > metrics["client"], metrics
        assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth + 1"), width
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        scrollport.screenshot(path=f"{SCREENSHOTS}/sigma-about-research-architecture-{width}.png")
        page.screenshot(path=f"{SCREENSHOTS}/sigma-about-information-dialog-{width}.png")
        scrollport.focus()
        expect(scrollport).to_be_focused()
        if width <= 600:
            page.keyboard.press("ArrowRight")
            page.wait_for_function(
                "(element) => element.scrollLeft > 0", arg=scrollport.element_handle()
            )
            scrollport.screenshot(
                path=f"{SCREENSHOTS}/sigma-about-research-keyboard-scroll-{width}.png"
            )
        print(f"About information architecture: {width}px, scroll metrics {metrics}, focus PASS")
        overview.locator("summary").click()
        expect(overview).not_to_have_attribute("open", "")
        wait_for_saved_disclosure(page, "researchArchitecture", False)
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(opener).to_be_focused()
        print(f"About backdrop: {width}px, Escape and return focus PASS")

    browser.close()

print("PASS real Chrome About backdrop and research architecture at desktop and mobile widths.")
