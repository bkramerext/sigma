"""Actual React/Vite staged-key dialog. No provider or API requests allowed."""

import os
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

UI = os.environ.get("SIGMA_BROWSER_BASE_URL", "http://127.0.0.1:5173").rstrip("/")


def main():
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
                viewport={"width": 1000, "height": 720}, service_workers="block"
            )

            def route_request(route):
                url = urlsplit(route.request.url)
                origin = urlsplit(UI)
                if (url.scheme, url.netloc) != (
                    origin.scheme,
                    origin.netloc,
                ) or url.path.startswith("/api/"):
                    escaped.append(url.path)
                    route.abort()
                else:
                    route.continue_()

            page.route("**/*", route_request)
            page.goto(UI + "/tests/provider-key-draft-dialog.html")
            dialog = page.get_by_role("dialog", name="Model provider")
            actions = page.get_by_label("Fixture actions")
            close = dialog.get_by_role("button", name="Close model provider")
            back = dialog.get_by_role("button", name="Back", exact=True)
            retry = dialog.get_by_role("button", name="Retry", exact=True)
            test_model = dialog.get_by_role("button", name="Test model", exact=True)
            cancel = dialog.get_by_role("button", name="Cancel", exact=True)
            page.get_by_role("button", name="Open blocked").click()
            expect(dialog).to_be_visible()
            expect(dialog.get_by_role("tab", name="Secondary")).to_have_attribute(
                "aria-selected", "true"
            )
            expect(test_model).to_be_disabled()
            expect(dialog.get_by_text("Model test unavailable. Access unverified.")).to_be_visible()
            expect(dialog.get_by_text("User-funded API key", exact=True)).to_be_visible()
            expect(dialog.get_by_text("ChatGPT", exact=True)).to_be_visible()
            expect(dialog.get_by_text("Key staged", exact=True)).to_be_visible()
            expect(actions).to_have_text("")
            back.click()
            expect(dialog.get_by_text("Model catalog unavailable.")).to_be_visible()
            expect(test_model).to_have_count(0)
            expect(actions).to_have_text("back:original-operation:r2")
            close.click()
            expect(dialog).to_have_count(0)
            page.get_by_role("button", name="Open catalog").click()
            cancel.click()
            expect(dialog.get_by_text("Draft cancelled.")).to_be_visible()
            expect(cancel).to_have_count(0)
            close.click()

            # No execution or publication even with a reviewed cost bound.
            for scenario in ("recovery", "expired"):
                page.get_by_role("button", name=f"Open {scenario}").click()
                expect(
                    dialog.get_by_text("Original model test result is unresolved.")
                ).to_be_visible()
                expect(dialog.get_by_text("Result unresolved", exact=True)).to_be_visible()
                expect(test_model).to_have_count(0)
                expect(back).to_have_count(0)
                expect(cancel).to_have_count(0)
                before = actions.inner_text()
                retry.click()
                toast = dialog.get_by_role("alert")
                expect(toast).to_have_count(1)
                expect(toast).to_contain_text("Original status unavailable.")
                expect(retry).to_have_count(1)
                expect(actions).to_have_text(before + "|status:original-operation:r2")
                toast.get_by_role("button", name="Dismiss request error").click()
                expect(toast).to_have_count(0)
                expect(retry).to_be_visible()
                retry.click()
                expect(
                    dialog.get_by_text("Original model test result is unresolved.")
                ).to_be_visible()
                expect(actions).to_have_text(
                    before + "|status:original-operation:r2|status:original-operation:r2"
                )
                expect(dialog.get_by_text("Succeeded", exact=False)).to_have_count(0)
                expect(dialog.get_by_role("button", name="Apply", exact=True)).to_have_count(0)
                close.click()
                expect(dialog).to_have_count(0)
            before = actions.inner_text()
            page.get_by_role("button", name="Open committed").click()
            expect(
                dialog.get_by_text("Succeeded. Model provider updated.", exact=False)
            ).to_be_visible()
            expect(dialog.get_by_text("Provider updated", exact=True)).to_be_visible()
            expect(test_model).to_have_count(0)
            expect(back).to_have_count(0)
            expect(retry).to_have_count(0)
            expect(cancel).to_have_count(0)
            expect(actions).to_have_text(before)
            close.click()
            page.get_by_role("button", name="Open selection").click()
            model = dialog.get_by_role("combobox", name="Model", exact=True)
            model.click()
            page.get_by_role("option", name="Luna", exact=True).click()
            dialog.get_by_role("combobox", name="Thinking", exact=True).click()
            page.get_by_role("option", name="Medium", exact=True).click()
            expect(test_model).to_be_disabled()
            expect(actions).to_contain_text("choose:original-operation:r1")
            close.click()

            before = actions.inner_text()
            page.get_by_role("button", name="Open automatic").click()
            expect(dialog.get_by_text("Provider updated", exact=True)).to_be_visible()
            expect(actions).to_have_text(before + "|commit:original-operation:r6")
            close.click()

            before = actions.inner_text()
            page.get_by_role("button", name="Open retry", exact=True).click()
            expect(dialog.get_by_role("alert")).to_have_count(1)
            expect(actions).to_have_text(before)
            retry.click()
            expect(dialog.get_by_text("Provider updated", exact=True)).to_be_visible()
            expect(actions).to_have_text(before + "|commit:original-operation:r6")
            close.click()
            assert not escaped, escaped
        finally:
            browser.close()


if __name__ == "__main__":
    main()
