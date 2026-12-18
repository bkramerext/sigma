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
        phase("escape-closed")
        page.keyboard.press("Escape")

        # One click performs only the scoped disconnect; there is no
        # secondary confirmation modal. The parent remains open for Reconnect.
        phase("dialog-disconnect")
        open_provider()
        provider = page.get_by_role("dialog", name="Model provider")
        expect(provider.get_by_role("combobox", name="Model", exact=True)).to_be_visible()
        expect(provider.get_by_role("combobox", name="Thinking", exact=True)).to_be_visible()
        open_disconnect()
        expect(page.get_by_role("dialog", name="Disconnect Gemini?")).to_have_count(0)

        phase("dialog-reconnect")
        provider = page.get_by_role("dialog", name="Model provider")
        expect(provider).to_be_visible()
        provider.get_by_role("button", name="Reconnect", exact=True).click()
        provider.get_by_role("combobox", name="Gemini Model", exact=True).click()
        page.get_by_role("option", name="Fixture A · $", exact=True).click()
        provider.get_by_role("combobox", name="Gemini Thinking", exact=True).click()
        page.get_by_role("option", name="High", exact=True).click()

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
