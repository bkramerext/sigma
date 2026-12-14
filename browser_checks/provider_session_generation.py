"""Run the real React provider-generation regression on the Vite development server."""

import os

from playwright.sync_api import sync_playwright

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
        result = page.locator("#result[data-status]")
        result.wait_for(timeout=30_000)
        assert result.get_attribute("data-status") == "pass", result.inner_text()
        assert not escaped_requests, escaped_requests
        print(result.inner_text(), flush=True)
    finally:
        browser.close()
