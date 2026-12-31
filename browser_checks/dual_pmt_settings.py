"""Real React dual-PMT dialog, offline deterministic provider HTTP.

Run on the existing Vite/Chromium browser fixture; no live inference or OAuth.
The settings service is independent from production code, so readback and
atomicity assertions are independent of the dialog's own local state.
"""

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from dual_pmt_assertions import (
    SlotPMT,
    assert_full_swap,
    assert_secondary_controls,
    assert_slot_edit,
    assert_unchanged,
)
from dual_pmt_settings_fixture import GEMINI, PERSONAL, SPONSORED, SettingsFixture
from playwright.sync_api import expect, sync_playwright

UI = os.environ.get("SIGMA_BROWSER_BASE_URL", "http://127.0.0.1:5173").rstrip("/")


def main():
    fixture = SettingsFixture()
    escaped = []
    api_requests = []
    test_ids = []
    execute_ids = []
    test_scenario = "blocked"
    original_results = {}
    one_shot_spent = False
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

            delayed_catalogs = []
            delay_initial_catalog = True

            def route_request(route):
                nonlocal one_shot_spent
                url = urlsplit(route.request.url)
                origin = urlsplit(UI)
                if (url.scheme, url.netloc) != (origin.scheme, origin.netloc):
                    escaped.append(route.request.url)
                    route.abort()
                elif url.path.startswith("/api/"):
                    api_requests.append((route.request.method, url.path, url.query))
                    if delay_initial_catalog and url.path.endswith("/models"):
                        delayed_catalogs.append(route)
                        return
                    if url.path == "/api/ai/providers/model-test/preview":
                        assert route.request.method == "POST"
                        query = parse_qs(url.query)
                        slot = query["slot"][0]
                        operation_id = query["operation_id"][0]
                        test_ids.append(operation_id)
                        if fixture.selected[slot] == PERSONAL:
                            catalog = fixture.catalog(PERSONAL, slot)
                            route.fulfill(
                                json={
                                    "operation_id": operation_id,
                                    "slot": slot,
                                    "model": catalog["selected_model_id"],
                                    "effort": catalog["selected_thinking_id"],
                                    "mode": "standard",
                                    "transport": "chatgpt",
                                    "funding": "personal",
                                    "budget_kind": "native_subscription_allowance",
                                    "region": None,
                                    "selection_revision": str(fixture.revision),
                                    "preference_revision": catalog["revision"],
                                    "budget_commitment": "c" * 64,
                                    "scope_commitment": "d" * 64,
                                    "one_shot": False,
                                    "maximum_reviewed_liability_usd": None,
                                    "maximum_test_liability_usd": None,
                                    "total_token_bound": None,
                                    "output_token_bound": None,
                                    "call_limit": 1,
                                    "execution_available": True,
                                    "status": "ready",
                                    "message": (
                                        "No model request was sent. One explicitly requested call "
                                        "uses ordinary Personal subscription allowance; upstream "
                                        "output and dollar limits are not verified."
                                    ),
                                }
                            )
                            return
                        if fixture.selected[slot] == SPONSORED:
                            route.fulfill(status=409, json={"status": "sponsored_test_unavailable"})
                            return
                        if fixture.selected[slot] != GEMINI:
                            route.fulfill(
                                status=404, json={"detail": "Model test preview unavailable."}
                            )
                            return
                        catalog = fixture.catalog(GEMINI, slot)
                        routine = test_scenario.startswith("routine_") and query.get("routine") == [
                            "true"
                        ]
                        one_shot = test_scenario.startswith("one_shot") and not routine
                        used = one_shot and one_shot_spent and test_scenario != "one_shot_race"
                        ready = test_scenario not in ("blocked", "metadata_denied") and not used
                        amount = (
                            "1.603584"
                            if routine
                            else "1.58"
                            if one_shot
                            else ("0.005" if ready else "1.576704")
                        )
                        status = (
                            "one_shot_used"
                            if used
                            else ("ready" if ready else "cost_bound_unavailable")
                        )
                        ceiling = amount if routine else "1.58" if one_shot and not used else "0.01"
                        route.fulfill(
                            json={
                                "operation_id": operation_id,
                                "slot": slot,
                                "model": catalog["selected_model_id"],
                                "effort": catalog["selected_thinking_id"],
                                "mode": "standard",
                                "transport": "gemini",
                                "funding": "google_project",
                                "region": "global",
                                "selection_revision": str(fixture.revision),
                                "preference_revision": catalog["revision"],
                                "budget_commitment": "a" * 64,
                                "scope_commitment": "b" * 64,
                                "one_shot": one_shot and not used,
                                **({"routine": True} if routine else {}),
                                "maximum_reviewed_liability_usd": amount,
                                "maximum_test_liability_usd": ceiling,
                                "total_token_bound": 1052672 if routine else 1049088,
                                "output_token_bound": 4096 if routine else 512,
                                "execution_available": ready,
                                "status": status,
                            }
                        )
                    elif url.path == "/api/ai/providers/model-test/check":
                        assert route.request.method == "POST"
                        query = parse_qs(url.query)
                        slot = query["slot"][0]
                        assert fixture.selected[slot] == GEMINI
                        catalog = fixture.catalog(GEMINI, slot)
                        route.fulfill(
                            json={
                                "operation_id": query["operation_id"][0],
                                "slot": slot,
                                "transport": "gemini",
                                "funding": "google_project",
                                "model": catalog["selected_model_id"],
                                "effort": catalog["selected_thinking_id"],
                                "mode": "standard",
                                "selection_revision": str(fixture.revision),
                                "preference_revision": catalog["revision"],
                                "project_access": {
                                    "iam": "denied"
                                    if test_scenario == "metadata_denied"
                                    else "verified",
                                    "vertex_api": "unknown",
                                    "billing": "unknown",
                                },
                                "generation_verified": False,
                            }
                        )
                    elif url.path == "/api/ai/providers/model-test/execute":
                        assert route.request.method == "POST" and test_scenario != "blocked"
                        consent = route.request.post_data_json
                        operation_id = consent["operation_id"]
                        assert operation_id == test_ids[-1] and operation_id not in execute_ids
                        assert consent["slot"] in ("primary", "secondary")
                        assert consent["consented"] is True
                        if fixture.selected[consent["slot"]] == PERSONAL:
                            catalog = fixture.catalog(PERSONAL, consent["slot"])
                            assert consent == {
                                "operation_id": operation_id,
                                "slot": consent["slot"],
                                "model": catalog["selected_model_id"],
                                "effort": catalog["selected_thinking_id"],
                                "mode": "standard",
                                "transport": "chatgpt",
                                "funding": "personal",
                                "budget_kind": "native_subscription_allowance",
                                "region": None,
                                "selection_revision": str(fixture.revision),
                                "preference_revision": catalog["revision"],
                                "budget_commitment": "c" * 64,
                                "scope_commitment": "d" * 64,
                                "one_shot": False,
                                "consented": True,
                            }
                            if test_scenario in ("native_stale", "native_stale_settled"):
                                # Another window changes the saved PMT before consent is
                                # accepted. The backend rejects before making a claim.
                                fixture.preferences[consent["slot"], PERSONAL] = (
                                    catalog["selected_model_id"],
                                    "low" if catalog["selected_thinking_id"] != "low" else "high",
                                    int(catalog["revision"]) + 1,
                                )
                                fixture.revision += 1
                                if test_scenario == "native_stale_settled":
                                    original_results[operation_id] = {
                                        "operation_id": operation_id,
                                        "slot": consent["slot"],
                                        "funding": "personal",
                                        "budget_kind": "native_subscription_allowance",
                                        "status": "not_dispatched",
                                        "http_status": None,
                                        "physical_receipt_verified": False,
                                    }
                                route.fulfill(status=409, json={"status": "execution_unavailable"})
                                return
                            execute_ids.append(operation_id)
                            verified = test_scenario in ("native_success", "native_lost")
                            status = (
                                "model_responded"
                                if verified
                                else (
                                    "response_not_verified"
                                    if test_scenario == "native_wrong"
                                    else "unknown"
                                )
                            )
                            result = {
                                "operation_id": operation_id,
                                "slot": consent["slot"],
                                "funding": "personal",
                                "budget_kind": "native_subscription_allowance",
                                "status": status,
                                "http_status": 200 if verified else None,
                                "physical_receipt_verified": verified,
                            }
                            original_results[operation_id] = result
                            if test_scenario == "native_lost":
                                route.abort()
                            else:
                                route.fulfill(json=result)
                            return
                        assert (
                            consent["model"]
                            == fixture.catalog(GEMINI, consent["slot"])["selected_model_id"]
                        )
                        assert consent["effort"] == "high" and consent["mode"] == "standard"
                        assert consent["budget_commitment"] == "a" * 64
                        assert consent["scope_commitment"] == "b" * 64
                        assert consent["one_shot"] is test_scenario.startswith("one_shot")
                        if test_scenario.startswith("routine_"):
                            assert consent["routine"] is True
                        assert "authorization_mode" not in consent
                        assert "maximum_test_liability_usd" not in consent
                        if test_scenario.startswith("one_shot"):
                            if one_shot_spent:
                                assert test_scenario == "one_shot_race"
                                route.fulfill(status=409, json={"status": "one_shot_used"})
                                return
                            one_shot_spent = True
                        execute_ids.append(operation_id)
                        http = (
                            200
                            if test_scenario
                            in (
                                "success",
                                "lost_success",
                                "one_shot_lost",
                                "routine_success",
                                "routine_lost_success",
                            )
                            or (
                                test_scenario == "routine_recovery"
                                and consent["model"] != "gemini-3.6-flash"
                            )
                            else 404
                        )
                        result = {
                            "slot": consent["slot"],
                            "status": (
                                "model_responded"
                                if http == 200
                                else "provider_rejected"
                                if test_scenario in ("routine_rejected", "routine_recovery")
                                else "unknown_held"
                            ),
                            "http_status": http,
                            "physical_receipt_verified": http == 200,
                            "execution_available": False,
                        }
                        original_results[operation_id] = result
                        if test_scenario in (
                            "lost_success",
                            "one_shot_lost",
                            "routine_lost_success",
                        ):
                            route.abort()
                        else:
                            route.fulfill(json=result)
                    elif url.path.startswith("/api/ai/providers/model-test/status/"):
                        assert route.request.method == "GET"
                        operation_id = url.path.rsplit("/", 1)[-1]
                        if operation_id in original_results:
                            route.fulfill(json=original_results[operation_id])
                        else:
                            route.fulfill(
                                status=404, json={"detail": "Original model test unavailable."}
                            )
                    else:
                        fixture.route(route)
                else:
                    route.continue_()

            page.route("**/*", route_request)
            page.goto(UI + "/tests/dual-pmt-settings.html")
            dialog = page.get_by_role("dialog", name="Model provider")
            primary = dialog.get_by_role("tab", name="Primary", exact=True)
            secondary = dialog.get_by_role("tab", name="Secondary", exact=True)
            master = dialog.get_by_role("checkbox", name="Enable model selection", exact=True)
            provider = dialog.get_by_role("combobox", name="Provider", exact=True)
            model = dialog.get_by_role("combobox", name="Model", exact=True)
            thinking = dialog.get_by_role("combobox", name="Thinking", exact=True)
            swap_primary = dialog.get_by_role("button", name="Swap with Secondary", exact=True)
            swap_secondary = dialog.get_by_role("button", name="Swap with Primary", exact=True)

            def open_dialog():
                page.get_by_role("button", name="Open provider fixture").click()
                expect(dialog).to_be_visible()
                expect(primary).to_have_attribute("aria-selected", "true")

            def close_dialog():
                dialog.get_by_role("button", name="Close model provider", exact=True).click()
                expect(dialog).to_have_count(0)

            def select(control, value):
                expect(control).to_be_enabled()
                control.click()
                page.get_by_role("option").and_(page.locator(f'[data-value="{value}"]')).click()

            def visible_pair(pair):
                expect(provider).to_have_attribute(
                    "data-value", fixture.connections[pair.connection_id]["provider"]
                )
                expect(model).to_have_attribute("data-value", pair.model_id)
                expect(thinking).to_have_attribute("data-value", pair.thinking_id)
                expect(model).to_be_enabled()
                expect(thinking).to_be_enabled()

            def ready_slot(tab, pair):
                tab.click()
                expect(tab).to_have_attribute("aria-selected", "true")
                visible_pair(pair)

            # Migration: opening the existing single-model state is read-only.
            start = fixture.readback()
            with page.expect_request(lambda req: urlsplit(req.url).path.endswith("/models")):
                page.get_by_role("button", name="Open provider fixture").click()
            expect(dialog.get_by_text("Getting connection status...", exact=True)).to_be_visible()
            expect(provider).to_have_count(0)
            expect(model).to_have_count(0)
            expect(thinking).to_have_count(0)
            expect(primary).to_have_count(0)
            assert delayed_catalogs
            delay_initial_catalog = False
            for route in delayed_catalogs:
                fixture.route(route)
            expect(primary).to_be_visible()
            expect(dialog.get_by_text("Getting connection status...", exact=True)).to_have_count(0)
            expect(
                dialog.get_by_role("status").filter(has_text="sponsored allowance: Unlimited")
            ).to_be_visible()
            expect(primary).to_be_enabled()
            expect(secondary).to_be_visible()
            expect(secondary).to_be_enabled()
            # The obsolete master checkbox is intentionally gone.
            expect(master).to_have_count(0)
            visible_pair(start.primary)
            expect(swap_primary).to_be_disabled()
            test_model = dialog.get_by_role("button", name="Test model", exact=True)
            expect(dialog.get_by_role("button", name="Check setup", exact=True)).to_have_count(0)
            expect(test_model).to_be_enabled()
            test_model.click()
            toast = dialog.locator(".model-provider-error-toast")
            expect(toast).to_contain_text(
                "This Sponsored API-key connection does not have a reviewed bounded model test."
            )
            expect(dialog.get_by_text("Succeeded", exact=True)).to_have_count(0)
            toast.get_by_role("button", name="Dismiss request error").click()
            expect(toast).to_have_count(0)
            assert not fixture.mutations
            secondary.click()
            expect(test_model).to_have_count(0)
            expect(secondary).to_have_attribute("aria-selected", "true")
            assert_secondary_controls(dialog, master, swap_secondary)
            expect(swap_secondary).to_be_disabled()
            expect(provider).to_have_attribute("data-value", "none")
            expect(
                dialog.get_by_text(
                    "Secondary is unconfigured; these roles use Primary.", exact=True
                )
            ).to_have_count(1)
            assert fixture.inventory()["secondary"]["configured"] is False
            assert fixture.role_connection("secondary") == SPONSORED
            assert not fixture.mutations
            assert_unchanged(start, fixture.readback())
            assert not fixture.receipts

            # Configure Secondary independently on the same connection.
            select(provider, "chatgpt_sponsored")
            visible_pair(SlotPMT(SPONSORED, "gpt-6-sol", "medium", True))
            assert_slot_edit(
                start,
                fixture.readback(),
                "secondary",
                SlotPMT(SPONSORED, "gpt-6-sol", "medium", True),
            )
            before = fixture.readback()
            select(model, "gpt-6-luna")
            visible_pair(SlotPMT(SPONSORED, "gpt-6-luna", "medium", True))
            assert_slot_edit(
                before,
                fixture.readback(),
                "secondary",
                SlotPMT(SPONSORED, "gpt-6-luna", "medium", True),
            )
            before = fixture.readback()
            select(thinking, "low")
            same_connection = SlotPMT(SPONSORED, "gpt-6-luna", "low", True)
            visible_pair(same_connection)
            assert_slot_edit(before, fixture.readback(), "secondary", same_connection)
            before_check = fixture.readback()
            count = len(fixture.mutations)
            test_model.click()
            expect(toast).to_contain_text(
                "This Sponsored API-key connection does not have a reviewed bounded model test."
            )
            toast.get_by_role("button", name="Dismiss request error").click()
            assert_unchanged(before_check, fixture.readback())
            assert len(fixture.mutations) == count

            # Switching to a higher cost model is one committed preference edit.
            before = fixture.readback()
            count = len(fixture.mutations)
            select(model, "gpt-6-sol")
            expect(dialog.get_by_role("group", name="Confirm higher model cost")).to_have_count(0)
            higher_pair = SlotPMT(SPONSORED, "gpt-6-sol", "medium", True)
            visible_pair(higher_pair)
            assert_slot_edit(before, fixture.readback(), "secondary", higher_pair)
            assert len(fixture.mutations) == count + 1
            # Returning restores the model-specific remembered Thinking.
            select(model, "gpt-6-luna")
            visible_pair(same_connection)

            # Same-connection swap must move model AND thinking, not just provider.
            ready_slot(primary, start.primary)
            before = fixture.readback()
            count = len(fixture.mutations)
            swap_primary.click()
            visible_pair(before.secondary)
            assert_full_swap(before, fixture.readback(), len(fixture.mutations) - count)
            ready_slot(secondary, before.primary)
            before = fixture.readback()
            count = len(fixture.mutations)
            swap_secondary.click()
            visible_pair(before.primary)
            assert_full_swap(before, fixture.readback(), len(fixture.mutations) - count)

            # Different provider/project, then both swap directions with durable readback.
            before = fixture.readback()
            select(provider, "gemini")
            gemini = SlotPMT(GEMINI, "gemini-4-neon", "medium", False)
            visible_pair(gemini)
            expect(dialog).to_contain_text("fixture-project")
            assert_slot_edit(before, fixture.readback(), "secondary", gemini)
            ready_slot(primary, start.primary)
            before = fixture.readback()
            count = len(fixture.mutations)
            swap_primary.click()
            visible_pair(before.secondary)
            assert_full_swap(before, fixture.readback(), len(fixture.mutations) - count)
            close_dialog()
            open_dialog()
            visible_pair(gemini)
            ready_slot(secondary, start.primary)
            before = fixture.readback()
            count = len(fixture.mutations)
            swap_secondary.click()
            visible_pair(before.primary)
            assert_full_swap(before, fixture.readback(), len(fixture.mutations) - count)

            # A rejected stale CAS cannot change either accepted tuple.
            # A concurrent accepted revision advances after the dialog's read.
            # Its complete saved PMTs are unchanged, but its old CAS is stale.
            fixture.revision += 1
            before = fixture.readback()
            count = len(fixture.mutations)
            swap_secondary.click()
            expect(dialog.get_by_text("Selection was rejected.", exact=False)).to_be_visible()
            assert_unchanged(before, fixture.readback())
            assert len(fixture.mutations) == count + 1
            close_dialog()
            # The concurrent writer advanced the authoritative owner revision
            # outside this tab. Reload provider context before the next accepted
            # write; remounting alone would retain stale parent inventory.
            page.reload()
            open_dialog()
            visible_pair(before.primary)
            ready_slot(secondary, before.secondary)

            # Browse-only keeps both persisted choices but disables Secondary.
            ready_slot(primary, before.primary)
            # The server commits before React publishes the controlled value.
            select(provider, "none")
            expect(master).to_have_count(0)
            expect(secondary).to_be_disabled()
            expect(provider).to_have_attribute("data-value", "none")
            disabled = fixture.readback()
            assert not disabled.enabled
            assert disabled.primary == before.primary and disabled.secondary == before.secondary
            assert fixture.role_connection("primary") is None
            assert fixture.role_connection("secondary") is None
            select(provider, "chatgpt_sponsored")
            expect(master).to_have_count(0)
            expect(secondary).to_be_enabled()
            visible_pair(before.primary)
            assert fixture.readback().secondary == before.secondary
            close_dialog()

            # Explicitly unavailable Secondary is NOT absent. Reopen after
            # a fresh provider session to load the changed authoritative inventory.
            fixture.connections[GEMINI]["availability"] = "unavailable"
            before = fixture.readback()
            count = len(fixture.mutations)
            page.reload()
            open_dialog()
            visible_pair(before.primary)
            secondary.click()
            expect(secondary).to_have_attribute("aria-selected", "true")
            expect(
                dialog.get_by_text("The saved Secondary connection is unavailable.", exact=True)
            ).to_be_visible()
            expect(swap_secondary).to_be_disabled()
            assert fixture.inventory()["secondary"]["configured"] is True
            assert fixture.role_connection("secondary") is None
            assert_unchanged(before, fixture.readback())
            assert len(fixture.mutations) == count
            assert not fixture.errors, fixture.errors
            assert not escaped, escaped
            # Reopen the actual dialog at short viewport sizes with the full
            # shared settings CSS (the standalone Vite fixture omits it).
            close_dialog()
            fixture = SettingsFixture(configured=True)
            fixture.models[GEMINI] += (("gemini-3.6-flash", "Gemini 3.6 Flash"),)
            fixture.preferences["secondary", GEMINI] = ("gemini-3.6-flash", "high", 1)
            start = fixture.readback()
            page.reload()
            page.add_style_tag(
                path=Path(__file__).resolve().parents[1] / "frontend/src/project-settings.css"
            )
            open_dialog()
            ready_slot(secondary, start.secondary)
            expect(dialog).to_have_css("width", "702px")
            expect(dialog).to_have_css("height", "680px")
            expect(dialog.locator('[data-provider-step="Provider"]')).to_have_css(
                "column-gap", "16px"
            )
            expect(dialog.locator('[data-provider-step="Provider"]')).to_have_css(
                "align-items", "baseline"
            )
            for label in ("Account", "Project"):
                controls = dialog.locator(
                    f'[data-provider-step="{label}"] .model-provider-step-controls'
                )
                expect(controls).to_have_css("align-items", "baseline")
            expect(test_model).to_be_in_viewport(ratio=1)
            test_ids.clear()

            # Hold the offline preview while the real React dialog displays
            # "Testing model…" and assert that the Test model action is gray,
            # disabled, and non-interactive. The general data-updating CSS
            # must not repaint this one disabled action copper.
            pending_previews = []

            def hold_preview(route):
                pending_previews.append(route)

            preview_pattern = "**/api/ai/providers/model-test/preview*"
            page.route(preview_pattern, hold_preview)
            test_model.click()
            expect(dialog.get_by_text("Testing model…", exact=True)).to_be_visible()
            expect(test_model).to_be_disabled()
            expect(test_model).to_have_attribute("aria-busy", "true")
            expect(test_model).to_have_css("color", "rgb(137, 148, 161)")
            expect(test_model).to_have_css("opacity", "0.55")
            assert len(pending_previews) == 1
            page.unroute(preview_pattern, hold_preview)
            pending_previews.pop().fallback()
            expect(
                dialog.get_by_text(
                    "Project access verified. Model response not tested.", exact=True
                )
            ).to_be_visible()
            expect(test_model).to_be_enabled()
            expect(test_model).to_have_attribute("aria-busy", "false")
            expect(toast).to_have_count(0)
            assert not execute_ids
            test_scenario = "metadata_denied"
            test_model.click()
            expect(toast).to_contain_text("Google denied access to this project")
            dismiss_error = toast.get_by_role("button", name="Dismiss request error")
            expect(dismiss_error.locator("svg")).to_have_count(1)
            expect(dismiss_error).to_have_css("position", "absolute")
            expect(dismiss_error).to_have_css("width", "28px")
            expect(dismiss_error).to_have_css("height", "28px")
            toast_box = toast.bounding_box()
            dismiss_box = dismiss_error.bounding_box()
            assert toast_box and dismiss_box
            assert abs(dismiss_box["y"] - toast_box["y"] - 10) <= 1
            right_edge = toast_box["x"] + toast_box["width"]
            assert abs(right_edge - dismiss_box["x"] - dismiss_box["width"] - 10) <= 1
            expect(dialog.get_by_text("Succeeded", exact=True)).to_have_count(0)
            expect(dialog.get_by_role("button", name="Check setup", exact=True)).to_have_count(0)
            assert not execute_ids
            assert_unchanged(start, fixture.readback())
            toast.get_by_role("button", name="Dismiss request error").click()
            expect(toast).to_have_count(0)
            test_scenario = "success"
            test_model.click()
            expect(dialog.get_by_text("Succeeded", exact=True)).to_be_visible()
            assert len(execute_ids) == 1 and execute_ids[0] == test_ids[-1]
            # A known success never substitutes for a fresh entitlement test.
            test_scenario = "lost_success"
            test_model.click()
            expect(toast).to_contain_text("outcome is unknown")
            assert len(execute_ids) == 2 and execute_ids[0] != execute_ids[1]
            close_dialog()
            open_dialog()
            ready_slot(secondary, start.secondary)
            test_model.click()
            expect(dialog.get_by_text("Succeeded (original test)", exact=True)).to_be_visible()
            assert len(execute_ids) == 2
            # Reconciled settlement permits a fresh explicit test. Simulate
            # Google revoking access without any local PMT revision change.
            test_scenario = "rejected"
            test_model.click()
            expect(toast).to_contain_text("configured Google Cloud project (404)")
            expect(dialog.get_by_text("Succeeded", exact=True)).to_have_count(0)
            assert len(execute_ids) == 3 and len(set(execute_ids)) == 3
            expect(toast).to_contain_text("no new model request will be sent")
            test_model.click()
            expect(toast).to_contain_text("configured Google Cloud project (404)")
            expect(test_model).to_be_enabled()
            assert len(execute_ids) == 3
            assert_unchanged(start, fixture.readback())
            body = dialog.locator(".model-provider-fields")
            close_button = dialog.get_by_role("button", name="Close model provider", exact=True)
            for width, height in ((600, 400), (390, 540), (390, 360)):
                page.set_viewport_size({"width": width, "height": height})
                body.evaluate("element => { element.scrollTop = 0; }")
                geometry = body.evaluate(
                    """element => ({
                        height: element.clientHeight,
                        content: element.scrollHeight,
                        width: element.clientWidth,
                        contentWidth: element.scrollWidth,
                        overflow: getComputedStyle(element).overflowY,
                        basis: getComputedStyle(element).flexBasis
                    })"""
                )
                assert geometry["height"] > 0, geometry
                assert geometry["contentWidth"] <= geometry["width"] + 1, geometry
                assert geometry["overflow"] == "auto" and geometry["basis"] == "0px", geometry
                if geometry["content"] > geometry["height"]:
                    body.hover()
                    page.mouse.wheel(0, 900)
                    page.wait_for_function(
                        "document.querySelector('.model-provider-fields').scrollTop > 0"
                    )
                    test_model.focus()
                    body.evaluate("element => { element.scrollTop = 0; }")
                    page.keyboard.press("End")
                    page.wait_for_function(
                        """() => {
                            const e = document.querySelector('.model-provider-fields');
                            return e.scrollTop > 0 &&
                                e.scrollTop + e.clientHeight >= e.scrollHeight - 2;
                        }"""
                    )
                if geometry["content"] > geometry["height"]:
                    # Wheel back up from the inline toast itself, not by
                    # assigning scrollTop or focusing a control above it.
                    toast.hover()
                    page.mouse.wheel(0, -1200)
                    page.wait_for_function(
                        "document.querySelector('.model-provider-fields').scrollTop <= 1"
                    )
                    expect(provider).to_be_in_viewport(ratio=1)
                    assert dialog.evaluate("element => element.scrollTop") == 0
                    body.hover()
                    page.mouse.wheel(0, 1200)
                    page.wait_for_function(
                        """() => {
                            const e = document.querySelector('.model-provider-fields');
                            return e.scrollTop + e.clientHeight >= e.scrollHeight - 2;
                        }"""
                    )
                bounds = body.bounding_box()
                last = toast.bounding_box()
                footer = swap_secondary.bounding_box()
                header = close_button.bounding_box()
                assert bounds and last and footer and header
                assert last["y"] + last["height"] <= bounds["y"] + bounds["height"] + 1
                assert footer["y"] >= bounds["y"] + bounds["height"] - 1
                assert header["y"] + header["height"] <= bounds["y"] + 1
                expect(close_button).to_be_in_viewport()
                expect(swap_secondary).to_be_in_viewport()
            assert_unchanged(start, fixture.readback())
            assert not fixture.mutations and not fixture.errors and not escaped
            close_dialog()

            # Separate mock browser session with a single deployment-wide grant.
            # Original ordinary tests above use their own independent mock policy.
            page.close()
            page = browser.new_page(
                service_workers="block", viewport={"width": 1200, "height": 900}
            )
            fixture.selected["primary"] = GEMINI
            fixture.preferences["primary", GEMINI] = ("gemini-3.6-flash", "high", 1)
            start = fixture.readback()
            test_scenario = "one_shot_lost"
            page.route("**/*", route_request)
            page.goto(UI + "/tests/dual-pmt-settings.html")
            dialog = page.get_by_role("dialog", name="Model provider")
            primary = dialog.get_by_role("tab", name="Primary", exact=True)
            secondary = dialog.get_by_role("tab", name="Secondary", exact=True)
            provider = dialog.get_by_role("combobox", name="Provider", exact=True)
            model = dialog.get_by_role("combobox", name="Model", exact=True)
            thinking = dialog.get_by_role("combobox", name="Thinking", exact=True)
            test_model = dialog.get_by_role("button", name="Test model", exact=True)
            toast = dialog.locator(".model-provider-error-toast")
            open_dialog()
            ready_slot(secondary, start.secondary)
            verified_access = dialog.get_by_text(
                "Project access verified. Model response not tested.", exact=True
            )
            test_model.click()
            expect(verified_access).to_be_visible()
            expect(toast).to_have_count(0)
            assert not one_shot_spent and len(execute_ids) == 3
            # The ordinary UI never consumes the exceptional grant. Simulate a
            # different operation having consumed it and repeat in both slots.
            one_shot_spent = True
            test_model.click()
            expect(verified_access).to_be_visible()
            expect(toast).to_have_count(0)
            ready_slot(primary, start.primary)
            test_model.click()
            expect(verified_access).to_be_visible()
            expect(test_model).to_be_enabled()
            assert len(execute_ids) == 3
            assert sum(path.endswith("/model-test/execute") for _, path, _ in api_requests) == 3
            close_dialog()
            assert_unchanged(start, fixture.readback())
            assert not fixture.mutations and not fixture.errors and not escaped
            # Personal native acceptance uses the actual mounted dialog, with
            # signed-in account selection and both slots. A fresh browser
            # session separates this matrix from the consumed Gemini grant.
            page.close()
            page = browser.new_page(
                service_workers="block", viewport={"width": 1200, "height": 900}
            )
            fixture = SettingsFixture(configured=True)
            fixture.selected = {"primary": PERSONAL, "secondary": PERSONAL}
            fixture.models[PERSONAL] = (("gpt-6.1-sol", "Sol"),)
            for slot in ("primary", "secondary"):
                fixture.preferences[slot, PERSONAL] = ("gpt-6.1-sol", "medium", 1)
            start = fixture.readback()
            test_ids.clear()
            execute_ids.clear()
            original_results.clear()
            page.route("**/*", route_request)
            page.goto(UI + "/tests/dual-pmt-settings.html")
            dialog = page.get_by_role("dialog", name="Model provider")
            primary = dialog.get_by_role("tab", name="Primary", exact=True)
            secondary = dialog.get_by_role("tab", name="Secondary", exact=True)
            provider = dialog.get_by_role("combobox", name="Provider", exact=True)
            model = dialog.get_by_role("combobox", name="Model", exact=True)
            thinking = dialog.get_by_role("combobox", name="Thinking", exact=True)
            test_model = dialog.get_by_role("button", name="Test model", exact=True)
            toast = dialog.locator(".model-provider-error-toast")
            open_dialog()
            visible_pair(start.primary)
            test_scenario = "native_success"
            test_model.click()
            expect(dialog.get_by_text("Succeeded", exact=True)).to_be_visible()
            assert len(execute_ids) == 1
            assert original_results[execute_ids[0]]["slot"] == "primary"
            ready_slot(secondary, start.secondary)
            test_scenario = "native_lost"
            test_model.click()
            expect(toast).to_be_visible()
            assert len(execute_ids) == 2
            original = execute_ids[-1]
            assert original_results[original]["slot"] == "secondary"
            close_dialog()
            open_dialog()
            ready_slot(secondary, start.secondary)
            test_model.click()
            expect(dialog.get_by_text("Succeeded (original test)", exact=True)).to_be_visible()
            assert len(execute_ids) == 2
            assert api_requests[-1][1].endswith("/status/" + original)
            test_scenario = "native_wrong"
            test_model.click()
            expect(toast).to_be_visible()
            expect(dialog.get_by_text("Succeeded", exact=True)).to_have_count(0)
            assert len(execute_ids) == 3
            # Use Primary for independent unknown receipt: no duplicate POST,
            # including after the dialog is closed and reopened.
            ready_slot(primary, start.primary)
            test_scenario = "native_unknown"
            test_model.click()
            expect(toast).to_be_visible()
            assert len(execute_ids) == 4
            original = execute_ids[-1]
            close_dialog()
            open_dialog()
            visible_pair(start.primary)
            test_model.click()
            expect(toast).to_be_visible()
            assert len(execute_ids) == 4
            assert api_requests[-1][1].endswith("/status/" + original)
            assert len(set(execute_ids)) == 4
            assert_unchanged(start, fixture.readback())
            assert not fixture.mutations and not fixture.errors and not escaped

            # A different saved PMT gets a separate diagnostic UUID. The old
            # receipt is never taken as proof for the new configuration.
            ready_slot(secondary, start.secondary)
            test_scenario = "native_stale_settled"
            test_model.click()
            expect(toast).to_contain_text("outcome is unknown")
            settled_id = test_ids[-1]
            assert original_results[settled_id]["status"] == "not_dispatched"
            assert settled_id not in execute_ids
            changed = fixture.readback()
            assert changed.secondary.thinking_id == "low"
            close_dialog()
            page.reload()
            open_dialog()
            ready_slot(secondary, changed.secondary)
            preview_count = len(test_ids)
            test_scenario = "native_success"
            test_model.click()
            expect(dialog.get_by_text("Succeeded", exact=True)).to_be_visible()
            assert len(execute_ids) == 5 and execute_ids[-1] != settled_id
            assert len(test_ids) == preview_count + 1
            assert_unchanged(changed, fixture.readback())

            # An uncertain old PMT is retained independently. Changing the
            # thinking level permits a new test, but returning to the old
            # exact configuration reconciles its original UUID without a send.
            ready_slot(secondary, changed.secondary)
            test_scenario = "native_stale"
            test_model.click()
            expect(toast).to_contain_text("outcome is unknown")
            stale_id = test_ids[-1]
            assert stale_id not in original_results and stale_id not in execute_ids
            changed = fixture.readback()
            assert changed.secondary.thinking_id == "high"
            preview_count = len(test_ids)
            close_dialog()
            page.reload()
            open_dialog()
            ready_slot(secondary, changed.secondary)
            test_scenario = "native_success"
            test_model.click()
            expect(dialog.get_by_text("Succeeded", exact=True)).to_be_visible()
            assert len(test_ids) == preview_count + 1
            assert len(execute_ids) == 6 and execute_ids[-1] != stale_id
            assert_unchanged(changed, fixture.readback())
            close_dialog()
            fixture.preferences["secondary", PERSONAL] = (
                changed.secondary.model_id,
                "low",
                int(fixture.catalog(PERSONAL, "secondary")["revision"]) + 1,
            )
            fixture.revision += 1
            page.reload()
            open_dialog()
            ready_slot(secondary, fixture.readback().secondary)
            request_count = len(api_requests)
            preview_count = len(test_ids)
            test_model.click()
            expect(toast).to_contain_text("original model test outcome is unknown or unavailable")
            assert len(test_ids) == preview_count and len(execute_ids) == 6
            assert api_requests[-1][0:2] == (
                "GET",
                "/api/ai/providers/model-test/status/" + stale_id,
            )
            assert not any(
                path.endswith("/model-test/execute") for _, path, _ in api_requests[request_count:]
            )
            assert not fixture.mutations and not fixture.errors and not escaped
            close_dialog()
            # A pre-upgrade attempted record has no PMT fingerprint.
            # A deliberate new test gets a separate UUID; preserve the
            # previous unknown hold without replaying the old operation.
            page.close()
            page = browser.new_page(
                service_workers="block", viewport={"width": 1200, "height": 900}
            )
            fixture = SettingsFixture(configured=True)
            fixture.selected = {"primary": PERSONAL, "secondary": PERSONAL}
            fixture.models[PERSONAL] = (("gpt-6.1-sol", "Sol"),)
            fixture.revision = 3
            for slot in ("primary", "secondary"):
                fixture.preferences[slot, PERSONAL] = ("gpt-6.1-sol", "medium", 3)
            test_ids.clear()
            execute_ids.clear()
            original_results.clear()
            test_scenario = "native_success"
            page.route("**/*", route_request)
            page.goto(UI + "/tests/dual-pmt-settings.html")
            dialog = page.get_by_role("dialog", name="Model provider")
            primary = dialog.get_by_role("tab", name="Primary", exact=True)
            secondary = dialog.get_by_role("tab", name="Secondary", exact=True)
            provider = dialog.get_by_role("combobox", name="Provider", exact=True)
            model = dialog.get_by_role("combobox", name="Model", exact=True)
            thinking = dialog.get_by_role("combobox", name="Thinking", exact=True)
            test_model = dialog.get_by_role("button", name="Test model", exact=True)
            toast = dialog.locator(".model-provider-error-toast")
            legacy_key = "sigma.model-test.dual-pmt-browser-fixture.primary"
            legacy_id = "12345678-1234-4234-8234-123456789abc"
            legacy = {
                "id": legacy_id,
                "scope": "d" * 64,
                "budget": "c" * 64,
                "attempted": True,
                "selection": "1",
                "preference": "1",
                "funding": "personal",
            }
            page.evaluate(
                "([key, value]) => sessionStorage.setItem(key, JSON.stringify(value))",
                [legacy_key, legacy],
            )
            open_dialog()
            visible_pair(fixture.readback().primary)
            test_model.click()
            expect(dialog.get_by_text("Succeeded", exact=True)).to_be_visible()
            assert len(test_ids) == len(execute_ids) == 1
            assert execute_ids[-1] != legacy_id
            assert any(path.endswith("/status/" + legacy_id) for _, path, _ in api_requests)
            assert (
                page.evaluate("key => JSON.parse(sessionStorage.getItem(key))", legacy_key)
                == legacy
            )
            original_results[legacy_id] = {
                "operation_id": legacy_id,
                "slot": "primary",
                "funding": "personal",
                "budget_kind": "native_subscription_allowance",
                "status": "unknown",
                "http_status": None,
                "physical_receipt_verified": False,
            }
            close_dialog()
            page.reload()
            open_dialog()
            visible_pair(fixture.readback().primary)
            test_model.click()
            expect(dialog.get_by_text("Succeeded", exact=True)).to_be_visible()
            assert len(test_ids) == len(execute_ids) == 2
            assert len(set(execute_ids)) == 2 and legacy_id not in execute_ids
            assert (
                page.evaluate("key => JSON.parse(sessionStorage.getItem(key))", legacy_key)
                == legacy
            )
            original_results[legacy_id]["status"] = "not_dispatched"
            test_model.click()
            expect(dialog.get_by_text("Succeeded", exact=True)).to_be_visible()
            assert len(test_ids) == len(execute_ids) == 3
            assert legacy_id not in execute_ids
            assert page.evaluate("key => sessionStorage.getItem(key)", legacy_key) is None
            assert not fixture.mutations and not fixture.errors and not escaped
            close_dialog()

            # A newly committed selection triggers one ordinary test. Opening
            # or reopening a dialog is read-only and never requests inference.
            page.close()
            page = browser.new_page(
                service_workers="block", viewport={"width": 1200, "height": 900}
            )
            fixture = SettingsFixture(configured=True)
            fixture.selected = {"primary": PERSONAL, "secondary": PERSONAL}
            fixture.models[PERSONAL] = (("gpt-6.1-sol", "Sol"), ("gpt-6-luna", "Luna"))
            for slot in ("primary", "secondary"):
                fixture.preferences[slot, PERSONAL] = ("gpt-6.1-sol", "medium", 1)
            fixture.preferences["secondary", PERSONAL] = (None, None, 1)
            test_ids.clear()
            execute_ids.clear()
            original_results.clear()
            test_scenario = "native_success"
            page.route("**/*", route_request)
            page.goto(UI + "/tests/dual-pmt-settings.html")
            dialog = page.get_by_role("dialog", name="Model provider")
            primary = dialog.get_by_role("tab", name="Primary", exact=True)
            secondary = dialog.get_by_role("tab", name="Secondary", exact=True)
            provider = dialog.get_by_role("combobox", name="Provider", exact=True)
            model = dialog.get_by_role("combobox", name="Model", exact=True)
            thinking = dialog.get_by_role("combobox", name="Thinking", exact=True)
            test_model = dialog.get_by_role("button", name="Test model", exact=True)
            toast = dialog.locator(".model-provider-error-toast")
            open_dialog()
            visible_pair(fixture.readback().primary)
            page.wait_for_timeout(1000)
            assert not test_ids and not execute_ids
            select(thinking, "high")
            succeeded = dialog.get_by_text("Succeeded", exact=True)
            expect(succeeded).to_be_visible()
            button_box, success_box = test_model.bounding_box(), succeeded.bounding_box()
            assert button_box and success_box
            assert success_box["x"] >= button_box["x"] + button_box["width"]
            centers = [box["y"] + box["height"] / 2 for box in (button_box, success_box)]
            assert abs(centers[0] - centers[1]) <= 2
            assert len(test_ids) == len(execute_ids) == 1
            summary = dialog.get_by_role("region", name="Connection summary")
            expect(summary).to_contain_text("Primary uses ChatGPT")
            expect(summary).to_contain_text("High thinking")
            close_dialog()
            open_dialog()
            visible_pair(fixture.readback().primary)
            page.wait_for_timeout(1000)
            assert len(test_ids) == len(execute_ids) == 1
            secondary.click()
            expect(model).to_have_attribute("data-value", "gpt-6-luna")
            expect(thinking).to_have_attribute("data-value", "low")
            expect(dialog.get_by_text("Succeeded", exact=True)).to_be_visible()
            assert len(test_ids) == len(execute_ids) == 2
            assert fixture.preferences["secondary", PERSONAL][:2] == ("gpt-6-luna", "low")
            expect(summary).to_contain_text("Secondary uses ChatGPT")
            expect(summary).to_contain_text("Low thinking")
            expect(dialog.locator(".model-provider-billing")).to_have_count(0)
            expect(dialog.get_by_text("Connection incomplete", exact=False)).to_have_count(0)
            close_dialog()

            # The reviewed one-shot Gemini authorization is never consumed
            # automatically, even when the preview says execution is ready.
            page.close()
            page = browser.new_page(
                service_workers="block", viewport={"width": 1200, "height": 900}
            )
            fixture = SettingsFixture(configured=True)
            fixture.models[GEMINI] += (("gemini-3.6-flash", "Gemini 3.6 Flash"),)
            fixture.selected["primary"] = GEMINI
            fixture.preferences["primary", GEMINI] = ("gemini-3.6-flash", "medium", 1)
            test_ids.clear()
            execute_ids.clear()
            original_results.clear()
            one_shot_spent = False
            test_scenario = "one_shot_lost"
            page.route("**/*", route_request)
            page.goto(UI + "/tests/dual-pmt-settings.html")
            dialog = page.get_by_role("dialog", name="Model provider")
            primary = dialog.get_by_role("tab", name="Primary", exact=True)
            secondary = dialog.get_by_role("tab", name="Secondary", exact=True)
            provider = dialog.get_by_role("combobox", name="Provider", exact=True)
            model = dialog.get_by_role("combobox", name="Model", exact=True)
            thinking = dialog.get_by_role("combobox", name="Thinking", exact=True)
            test_model = dialog.get_by_role("button", name="Test model", exact=True)
            toast = dialog.locator(".model-provider-error-toast")
            open_dialog()
            visible_pair(fixture.readback().primary)
            select(thinking, "high")
            page.wait_for_timeout(1500)
            expect(toast).to_have_count(0)
            expect(test_model).to_be_enabled()
            assert len(test_ids) == 1 and not execute_ids and not one_shot_spent
            expect(
                dialog.get_by_text(
                    "Project access verified. Model response not tested.", exact=True
                )
            ).to_be_visible()
            test_model.click()
            expect(
                dialog.get_by_text(
                    "Project access verified. Model response not tested.", exact=True
                )
            ).to_be_visible()
            expect(toast).to_have_count(0)
            assert not execute_ids and not one_shot_spent

            # The exceptional grant can be exhausted: explicit routine tests
            # still make a fresh admitted request, and never consume the grant.
            one_shot_spent = True
            test_scenario = "routine_success"
            for count in (1, 2):
                test_model.click()
                expect(dialog.get_by_text("Succeeded", exact=True)).to_be_visible()
                expect(test_model).to_be_enabled()
                assert len(execute_ids) == count
            assert len(set(execute_ids)) == 2 and one_shot_spent
            # A confirmed 404 triggers discovery in the same interaction.
            # The compatible fallback is actually tested and retained.
            test_scenario = "routine_recovery"
            test_model.click()
            expect(dialog.get_by_text("Succeeded — Neon verified.", exact=True)).to_be_visible()
            expect(test_model).to_be_enabled()
            assert len(set(execute_ids)) == 4
            assert fixture.readback().primary.model_id == "gemini-4-neon"
            expect(toast).to_have_count(0)
            # Reconcile a lost execution response automatically; no second send.
            test_scenario = "routine_lost_success"
            test_model.click()
            expect(dialog.get_by_text("Succeeded", exact=True)).to_be_visible()
            expect(test_model).to_be_enabled()
            assert len(set(execute_ids)) == 5
            expect(toast).to_have_count(0)
            assert not fixture.errors and not escaped
            close_dialog()
            print("Dual-PMT settings browser acceptance passed", flush=True)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
