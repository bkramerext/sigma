"""Run the real React provider-generation regression on the Vite development server."""

import os

from playwright.sync_api import expect, sync_playwright

UI = os.environ.get("SIGMA_BROWSER_BASE_URL", "http://127.0.0.1:5173").rstrip("/")

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(
        executable_path=os.environ.get(
            "SIGMA_BROWSER_EXECUTABLE",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ),
        headless=True,
    )
    try:
        page = browser.new_page()
        # The harness mocks provider HTTP itself. Never forward an escaped
        # provider request to a real API, even if the development proxy exists.
        escaped_requests: list[str] = []

        def reject_api(route):
            escaped_requests.append(route.request.url)
            route.abort()

        page.route("**/api/**", reject_api)
        page.goto(UI + "/tests/provider-session-generation.html")
        result = page.locator("#result")

        def phase(name: str) -> None:
            expect(result).to_have_attribute("data-phase", name, timeout=30_000)

        def open_provider() -> None:
            page.get_by_role("button", name="Open provider fixture").click()

        def open_disconnect() -> None:
            page.get_by_role("button", name="Disconnect Gemini", exact=True).click()

        phase("dialog-escape")
        open_provider()
        open_disconnect()
        phase("escape-confirmation")
        page.keyboard.press("Escape")
        phase("dialog-stale")
        open_disconnect()
        phase("close-stale")
        confirmation = page.get_by_role("dialog", name="Disconnect Gemini?")
        expect(confirmation.get_by_role("button", name="Disconnect", exact=True)).to_be_disabled()
        page.keyboard.press("Escape")
        expect(confirmation).to_have_count(0)
        page.keyboard.press("Escape")

        phase("dialog-disconnect")
        open_provider()
        open_disconnect()
        page.get_by_role("dialog", name="Disconnect Gemini?").get_by_role(
            "button", name="Disconnect", exact=True
        ).click()

        phase("dialog-reconnect")
        open_provider()
        provider = page.get_by_role("dialog", name="Model provider")
        provider.get_by_role("combobox", name="Provider").click()
        provider.get_by_role("option", name="Gemini", exact=True).click()
        provider.get_by_role("button", name="Connect", exact=True).click()

        phase("model-minimal")
        page.get_by_role("button", name="Model Fixture A · $, Thinking · High").press("ArrowDown")
        phase("model-switch")
        page.get_by_role("button", name="Model Fixture A · $, Thinking · Minimal").click(
            position={"x": 8, "y": 4}
        )
        result = page.locator("#result[data-status]")
        result.wait_for(timeout=30_000)
        assert result.get_attribute("data-status") == "pass", result.inner_text()
        assert not escaped_requests, escaped_requests
        print(result.inner_text(), flush=True)
    finally:
        browser.close()
