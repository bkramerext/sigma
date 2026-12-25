"""Offline browser acceptance of the real direct-key provider dialog.

Reuses the dual-PMT Vite harness and independent settings fixture; never
contacts a real provider. Run with its existing Vite/Chromium setup.
"""

import os
from urllib.parse import urlsplit

from dual_pmt_settings_fixture import PERSONAL, PREFIX, SLOTS, SPONSORED, SettingsFixture
from playwright.sync_api import expect, sync_playwright

UI = os.environ.get("SIGMA_BROWSER_BASE_URL", "http://127.0.0.1:5173").rstrip("/")
DIRECT = "fixture-direct-key"
SECRET = "synthetic-browser-fixture-not-a-real-key"


class DirectKeySettings(SettingsFixture):
    def __init__(self):
        super().__init__(configured=True)
        self.key_revision = "0"
        self.key_writes = 0
        self.test_previews = []
        self.personal_pro_preferences = dict.fromkeys(SLOTS, None)
        self.connections[DIRECT] = {
            "connection_id": DIRECT,
            "provider": "chatgpt",
            "connection_method": "api_key",
            "sponsored": False,
            "availability": "unavailable",
        }
        self.models[DIRECT] = (("gpt-6-sol", "Sol"), ("gpt-6-luna", "Luna"))
        for connection in (PERSONAL, SPONSORED):
            self.models[connection] += (("gpt-6-astra", "Astra"),)
        for slot in SLOTS:
            self.preferences[slot, DIRECT] = ("gpt-6-sol", "medium", 1)

    def catalog(self, connection, slot):
        result = super().catalog(connection, slot)
        if connection in (PERSONAL, SPONSORED):
            labels = {
                "gpt-6-luna": ("Luna · Economy ($)", "$"),
                "gpt-6-sol": ("Sol · Balanced ($$)", "$$"),
                "gpt-6-astra": ("Astra · Advanced ($$$)", "$$$"),
            }
            for model in result["models"]:
                model["label"], model["relative_cost"] = labels[model["id"]]
        if connection == PERSONAL:
            for model in result["models"]:
                if model["id"] == "gpt-6-sol":
                    # Browser-account transport does not advertise Responses API Pro.
                    model["modes"] = [{"id": "standard", "label": "Standard"}]
                else:
                    model["efforts"] = [{"id": "low", "label": "Low"}]
            prefer_pro = self.personal_pro_preferences[slot]
            if prefer_pro is not None:
                result["prefer_pro"] = prefer_pro
            result["selected_mode_id"] = "standard"
        return result

    def _preference(self, body, connection):
        if connection != PERSONAL:
            return super()._preference(body, connection)
        body = dict(body)
        mode = body.pop("mode_id", None)
        prefer_pro = body.pop("prefer_pro", None)
        slot = body.get("slot", "primary")
        if (
            mode not in (None, "standard")
            or (prefer_pro is not None and (type(prefer_pro) is not bool or mode is not None))
            or (prefer_pro is not None and "expected_selection_revision" not in body)
            or (self.personal_pro_preferences[slot] is True and prefer_pro is None)
            or (body["model_id"] == "gpt-6-luna" and body["thinking_id"] != "low")
        ):
            return "preference_unavailable"
        result = super()._preference(body, connection)
        if result is None:
            self.personal_pro_preferences[slot] = prefer_pro
        return result

    def inventory(self):
        return {
            **super().inventory(),
            "api_key_configuration_available": True,
            "api_key_revision": self.key_revision if self._available(DIRECT) else None,
        }

    def key_status(self):
        return {
            "configured": self._available(DIRECT),
            "revision": self.key_revision,
            "key_length": len(SECRET) if self._available(DIRECT) else 0,
        }

    def rotate(self):
        self.key_revision = f"{int(self.key_revision, 16) + 1:032x}"

    def request(self, method, url, body=None):
        path = urlsplit(url).path
        if path == PREFIX + "/model-test/preview":
            assert method == "POST"
            assert "slot=secondary" in url
            self.test_previews.append(url)
            # Match the saved native connection's current fail-closed preview.
            # No execute request is allowed by this fixture.
            return 404, {"detail": "Model test preview unavailable."}
        if path != PREFIX + "/api-key":
            return super().request(method, url, body)
        if method == "GET":
            return 200, self.key_status()
        assert method == "PUT" and body is not None
        assert set(body) == {"key", "expected_revision", "expected_key_revision"}
        assert body["key"] in (SECRET, None)
        if (
            body["expected_revision"] != str(self.revision)
            or body["expected_key_revision"] != self.key_revision
        ):
            return 409, {"detail": "API-key configuration not confirmed. Refresh status."}
        self.rotate()
        self.key_writes += 1
        self.connections[DIRECT]["availability"] = (
            "available" if body["key"] is not None else "unavailable"
        )
        return 200, self.key_status()


def main():
    fixture = DirectKeySettings()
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
                service_workers="block", viewport={"width": 1200, "height": 900}
            )

            def route_request(route):
                url = urlsplit(route.request.url)
                origin = urlsplit(UI)
                if (url.scheme, url.netloc) != (origin.scheme, origin.netloc):
                    escaped.append(url.netloc)
                    route.abort()
                elif url.path.startswith("/api/"):
                    fixture.route(route)
                else:
                    route.continue_()

            page.route("**/*", route_request)
            page.goto(UI + "/tests/dual-pmt-settings.html")
            dialog = page.get_by_role("dialog", name="Model provider")
            provider = dialog.get_by_role("combobox", name="Provider", exact=True)
            method = dialog.get_by_role("radiogroup", name="Connection method", exact=True)
            model = dialog.get_by_role("combobox", name="Model", exact=True)
            thinking = dialog.get_by_role("combobox", name="Thinking", exact=True)
            secondary = dialog.get_by_role("tab", name="Secondary", exact=True)
            test_model = dialog.get_by_role("button", name="Test model", exact=True)
            use_connection = dialog.get_by_role("button", name="Use API key")

            def open_dialog():
                page.get_by_role("button", name="Open provider fixture").click()
                expect(dialog).to_be_visible()

            expect(dialog.get_by_role("button", name="Check setup", exact=True)).to_have_count(0)

            def close_dialog():
                dialog.get_by_role("button", name="Close model provider", exact=True).click()
                expect(dialog).to_have_count(0)

            def select(control, value):
                expect(control).to_be_enabled()
                control.click()
                page.get_by_role("option").and_(page.locator(f'[data-value="{value}"]')).click()

            def check_cost_labels():
                expect(model.locator("span").first).to_have_text("Sol · Balanced ($$)")
                model.click()
                menu = page.get_by_role("listbox", name="Model", exact=True)
                for label in (
                    "Luna · Economy ($)",
                    "Sol · Balanced ($$)",
                    "Astra · Advanced ($$$)",
                ):
                    expect(menu.get_by_role("option", name=label, exact=True)).to_be_visible()
                page.keyboard.press("Escape")

            def assert_swap_edge(name):
                swap = dialog.get_by_role("button", name=name, exact=True)
                expect(swap).to_be_in_viewport(ratio=1)
                frame = dialog.bounding_box()
                box = swap.bounding_box()
                assert frame and box
                right = frame["x"] + frame["width"] - box["x"] - box["width"]
                bottom = frame["y"] + frame["height"] - box["y"] - box["height"]
                assert 0 <= right <= 20 and 0 <= bottom <= 16, (right, bottom)

            def rejected_native_test():
                expect(test_model).to_be_enabled()
                test_model.click()
                toast = dialog.get_by_role("alert").filter(
                    has_text="Model test unavailable for this saved provider."
                )
                expect(toast).to_contain_text("No model request was sent.")
                expect(toast).to_be_in_viewport(ratio=1)
                return toast

            start = fixture.readback()
            open_dialog()
            check_cost_labels()
            assert_swap_edge("Swap with Secondary")
            secondary.click()
            expect(model).to_have_attribute("data-value", "gemini-4-neon")
            select(provider, "chatgpt")
            expect(method.get_by_role("radio", name="Account sign-in", exact=True)).to_be_visible()
            expect(model).to_have_count(0)
            expect(thinking).to_have_count(0)
            expect(test_model).to_have_count(0)
            assert fixture.readback() == start and not fixture.mutations
            method.get_by_text("API key", exact=True).click()
            expect(method.get_by_role("radio", name="API key", exact=True)).to_be_checked()
            # Password inputs have no implicit textbox role in Chromium.
            field = dialog.locator('input[type="password"][aria-label="API key"]')
            save_key = dialog.get_by_role("button", name="Save", exact=True)
            expect(field).to_be_enabled()
            expect(save_key).to_be_enabled()
            expect(dialog.get_by_text("Shared API key", exact=True)).to_have_count(0)
            expect(dialog.get_by_text("No API key configured.", exact=True)).to_have_count(0)
            expect(field).to_have_attribute(
                "data-tooltip",
                "OpenAI API charges are billed separately to your API account. "
                "A saved key is shared by both slots; replacing or removing it affects both.",
            )
            # The two method choices now have separate rows, with the
            # selected method's controls below them. The key and save action
            # remain horizontally aligned as a unit.
            account_radio = method.get_by_role("radio", name="Account sign-in", exact=True)
            key_radio = method.get_by_role("radio", name="API key", exact=True)
            baseline_delta = dialog.locator('[data-provider-step="Connection"]').evaluate(
                """row => {
                    function baseline(el) {
                        const mark = document.createElement('span');
                        mark.style.cssText = 'display:inline-block;width:0;height:0;vertical-align:baseline';
                        el.append(mark);
                        const y = mark.getBoundingClientRect().top;
                        mark.remove();
                        return y;
                    }
                    return Math.abs(baseline(row.querySelector('.model-provider-step-label'))
                        - baseline(row.querySelector('.model-provider-radios label span')));
                }"""
            )
            assert baseline_delta <= 2, baseline_delta
            geometry = [item.bounding_box() for item in (account_radio, key_radio, field, save_key)]
            assert all(geometry), geometry
            account_box, key_box, field_box, save_box = geometry
            assert account_box["y"] + account_box["height"] <= key_box["y"], geometry
            assert 0 <= field_box["y"] - key_box["y"] - key_box["height"] <= 18, geometry
            assert field_box["width"] >= 260, geometry
            assert abs(account_box["x"] - key_box["x"]) < 1, geometry
            centers = [box["y"] + box["height"] / 2 for box in (field_box, save_box)]
            assert abs(centers[0] - centers[1]) < 5, geometry
            assert abs(field_box["x"] - key_box["x"]) < 1, geometry
            assert field_box["x"] + field_box["width"] <= save_box["x"], geometry
            expect(field).to_have_attribute("type", "password")
            field.fill(SECRET)
            save_key.click()
            expect(use_connection).to_be_enabled()
            expect(field).to_have_value("")
            expect(field).to_have_attribute("placeholder", "•" * len(SECRET))
            assert fixture.readback() == start and not fixture.mutations
            assert fixture.key_writes == 1
            expect(model).to_have_count(0)
            expect(test_model).to_have_count(0)
            use_connection.click()
            expect(model).to_have_attribute("data-value", "gpt-6-sol")
            expect(thinking).to_have_attribute("data-value", "medium")
            assert fixture.selected == {"primary": SPONSORED, "secondary": DIRECT}
            assert fixture.readback().primary == start.primary
            assert len(fixture.mutations) == 1
            accepted = fixture.readback()

            # The explicit account radio choice reuses its verified account
            # without a second confirmation or a new OAuth exchange.
            # Observe rendered frames during the switch. An Account radio
            # must never be checked while its new controls are still missing.
            page.evaluate(
                """() => {
                    window.methodFrames = [];
                    window.methodFrameObserver = new MutationObserver(() => {
                        const account = document.querySelector(
                            '.model-provider-radios input[value="account"]'
                        );
                        const dialog = account?.closest('dialog');
                        if (account?.checked && dialog) {
                            window.methodFrames.push({
                                change: Array.from(dialog.querySelectorAll('button'))
                                    .some(b => b.textContent.trim() === 'Change account...'),
                                model: !!dialog.querySelector('[aria-label="Model"]')
                            });
                        }
                    });
                    window.methodFrameObserver.observe(document.body, {
                        subtree: true, childList: true, attributes: true,
                    });
                }"""
            )
            method.get_by_text("Account sign-in", exact=True).click()
            expect(method.get_by_role("radio", name="Account sign-in", exact=True)).to_be_checked()
            expect(
                dialog.get_by_role("button", name="Change account...", exact=True)
            ).to_be_visible()
            frames = page.evaluate(
                "() => { window.methodFrameObserver.disconnect(); return window.methodFrames; }"
            )
            assert frames and all(f["change"] and f["model"] for f in frames), frames
            expect(use_connection).to_have_count(0)
            expect(model).to_be_visible()
            assert fixture.selected == {"primary": SPONSORED, "secondary": PERSONAL}
            assert fixture.readback().primary == accepted.primary
            assert len(fixture.mutations) == 2
            # Direct API billing still requires a deliberate payer activation.
            method.get_by_role("radio", name="API key", exact=True).click()
            expect(model).to_have_count(0)
            expect(use_connection).to_be_enabled()
            assert fixture.selected["secondary"] == PERSONAL
            use_connection.click()
            expect(model).to_have_attribute("data-value", "gpt-6-sol")
            expect(thinking).to_have_attribute("data-value", "medium")
            assert fixture.selected == {"primary": SPONSORED, "secondary": DIRECT}
            assert fixture.readback().primary == accepted.primary
            assert len(fixture.mutations) == 3
            accepted = fixture.readback()
            close_dialog()
            open_dialog()
            secondary.click()
            expect(method.get_by_role("radio", name="API key", exact=True)).to_be_checked()
            expect(model).to_have_attribute("data-value", "gpt-6-sol")

            # Rotate in another tab without changing the global selection CAS.
            # The old dialog must immediately retire its old key catalog.
            fixture.rotate()
            page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
            expect(
                dialog.get_by_text("Saved provider settings changed.", exact=False)
            ).to_be_visible()
            expect(model).to_have_count(0)
            expect(test_model).to_have_count(0)
            assert fixture.readback() == accepted
            close_dialog()
            open_dialog()
            secondary.click()
            expect(model).to_have_attribute("data-value", "gpt-6-sol")
            expect(method.get_by_role("radio", name="API key", exact=True)).to_be_checked()
            dialog.get_by_role("button", name="Remove key", exact=True).click()
            confirmation = dialog.get_by_role("group", name="Confirm API key removal")
            expect(confirmation).to_be_visible()
            confirmation.get_by_role("button", name="Cancel", exact=True).click()
            assert fixture.key_writes == 1
            dialog.get_by_role("button", name="Remove key", exact=True).click()
            confirmation.get_by_role("button", name="Confirm", exact=True).click()
            expect(dialog.get_by_role("button", name="Save", exact=True)).to_be_enabled()
            expect(dialog.get_by_text("No API key configured.", exact=True)).to_have_count(0)
            assert fixture.key_writes == 2
            assert fixture.readback() == accepted
            assert fixture.effective("secondary") is None
            assert fixture.effective("primary") == SPONSORED
            expect(model).to_have_count(0)
            expect(test_model).to_have_count(0)
            # Exercise actual account capabilities and independent slot state.
            method.get_by_role("radio", name="Account sign-in", exact=True).click()
            mode = dialog.get_by_role("checkbox", name="Enable when available", exact=True)
            expect(mode).not_to_be_checked()
            expect(dialog.locator('[data-provider-step="Pro mode"]')).to_be_visible()
            select(thinking, "high")
            expect(thinking).to_have_attribute("data-value", "high")
            mode.click()
            expect(mode).to_be_checked()
            summary = dialog.get_by_role("region", name="Connection summary")
            expect(summary).to_contain_text("Standard mode")
            assert fixture.personal_pro_preferences["secondary"] is True
            select(model, "gpt-6-luna")
            expect(thinking).to_have_attribute("data-value", "low")
            expect(mode).to_be_checked()
            expect(summary).to_contain_text("Standard mode")
            assert fixture.personal_pro_preferences["secondary"] is True
            select(model, "gpt-6-sol")
            expect(dialog.get_by_role("group", name="Confirm higher model cost")).to_have_count(0)
            expect(thinking).to_have_attribute("data-value", "high")
            expect(mode).to_be_checked()
            expect(summary).to_contain_text("Standard mode")
            mode.click()
            expect(mode).not_to_be_checked()
            expect(summary).to_contain_text("Standard mode")
            assert fixture.personal_pro_preferences["secondary"] is False
            assert fixture.selected["primary"] == SPONSORED
            assert fixture.personal_pro_preferences["primary"] is None
            check_cost_labels()
            assert_swap_edge("Swap with Primary")
            body = dialog.locator(".model-provider-fields")
            body.evaluate("(el) => {el.scrollTop = 0}")
            toast = rejected_native_test()
            # The bottom summary may overflow the fixed-height dialog; the
            # diagnostic must scroll into view without moving the modal header.
            expect(dialog.get_by_role("button", name="Close model provider")).to_be_in_viewport()
            action_box = test_model.bounding_box()
            toast_box = toast.bounding_box()
            assert action_box and toast_box
            assert toast_box["y"] - action_box["y"] - action_box["height"] >= 8
            previews = len(fixture.test_previews)
            assert previews >= 1
            toast.get_by_role("button", name="Dismiss request error").click()
            rows = dialog.locator("[data-provider-step]")
            assert rows.count() >= 4
            summary = dialog.get_by_role("region", name="Connection summary")
            expect(summary).to_contain_text("Secondary uses ChatGPT")
            assert summary.evaluate("(r) => getComputedStyle(r).borderTopWidth") == "1px"
            assert rows.evaluate_all(
                "(rows) => rows.every((r, i) => !i || r.offsetTop > rows[i-1].offsetTop)"
            )
            assert rows.first.evaluate("(r) => getComputedStyle(r).borderBottomWidth") == "1px"
            dialog.screenshot(path="/tmp/provider-ui-compact-desktop.png")
            page.set_viewport_size({"width": 390, "height": 360})
            expect(dialog.get_by_role("button", name="Close model provider")).to_be_in_viewport()
            expect(dialog.get_by_role("button", name="Back", exact=True)).to_have_count(0)
            method.get_by_role("radio", name="Account sign-in", exact=True).focus()
            page.keyboard.press("ArrowRight")
            expect(model).to_have_count(0)
            expect(thinking).to_have_count(0)
            expect(mode).to_have_count(0)
            expect(test_model).to_have_count(0)
            method.get_by_role("radio", name="API key", exact=True).focus()
            page.keyboard.press("ArrowLeft")
            expect(thinking).to_have_attribute("data-value", "high")
            expect(mode).not_to_be_checked()
            assert_swap_edge("Swap with Primary")
            assert body.evaluate("(el) => el.scrollHeight > el.clientHeight")
            toast = rejected_native_test()
            assert len(fixture.test_previews) > previews
            expect(dialog.get_by_role("button", name="Close model provider")).to_be_in_viewport()
            expect(dialog.get_by_role("tab", name="Primary")).to_be_in_viewport()
            assert_swap_edge("Swap with Primary")
            toast.hover()
            page.mouse.wheel(0, -1200)
            page.wait_for_function(
                "document.querySelector('.model-provider-fields').scrollTop <= 1"
            )
            expect(provider).to_be_in_viewport(ratio=1)
            assert dialog.evaluate("el => el.scrollTop") == 0
            body.hover()
            page.mouse.wheel(0, 1200)
            page.wait_for_function(
                """() => {
                    const el = document.querySelector('.model-provider-fields');
                    return el.scrollTop + el.clientHeight >= el.scrollHeight - 2;
                }"""
            )
            toast.get_by_role("button", name="Dismiss request error").click()
            body.evaluate("(el) => {el.scrollTop = 0}")
            expect(provider).to_be_in_viewport(ratio=1)
            dialog.screenshot(path="/tmp/provider-ui-compact-narrow.png")
            storage = page.evaluate(
                "() => JSON.stringify({local: {...localStorage}, session: {...sessionStorage}})"
            )
            assert SECRET not in storage
            assert SECRET not in page.content()
            assert not fixture.errors, fixture.errors
            assert not escaped, escaped
        finally:
            browser.close()


if __name__ == "__main__":
    main()
