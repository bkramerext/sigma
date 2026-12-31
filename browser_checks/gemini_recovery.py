"""Actual React + production HTTP transport recovery; synthetic Google/API only."""

import os
from collections import Counter
from copy import deepcopy
from urllib.parse import urlsplit

from dual_pmt_settings_fixture import GEMINI, SettingsFixture
from playwright.sync_api import expect, sync_playwright

UI = os.environ.get("SIGMA_BROWSER_BASE_URL", "http://127.0.0.1:5173").rstrip("/")
PENDING = "fixture-pending-grant-1547"


class RecoveryFixture(SettingsFixture):
    def __init__(self, mode):
        super().__init__()
        self.gemini = self.connections.pop(GEMINI)
        self.mode = mode
        self.calls = Counter()
        self.consented = mode != "normal"
        self.pair = None

    def request(self, method, url, body=None):
        path = urlsplit(url).path
        if not path.startswith("/api/ai/gemini/"):
            return super().request(method, url, body)
        step = path.rsplit("/", 1)[-1]
        self.calls[step] += 1
        pending = {"pending_id": PENDING, "account_label": "gemini@example.invalid"}
        if step == "start":
            if self.mode == "conflict":
                return 409, {
                    "detail": {
                        "code": "confirmation_pending",
                        "message": "SECRET",
                        "diagnostic": "SECRET",
                    }
                }
            if self.mode == "busy-start":
                return 409, {"detail": {"code": "busy"}}
            if self.mode != "normal":
                return 200, pending
            return 200, {
                "attempt_id": "fixture-oauth-attempt-1547",
                "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?state=synthetic",
            }
        if step == "resume":
            if self.calls[step] == 1 and self.mode == "busy-start":
                return 409, {"detail": {"code": "busy"}}
            if self.mode == "replaced-resume":
                return 200, {
                    "pending_id": "replacement-pending-1547",
                    "account_label": "replacement@example.invalid",
                }
            return 200, pending
        if step == "status":
            if self.calls[step] == 1:
                return 409, {"detail": {"code": "busy"}}
            return 200, {"status": "project_selection", **pending} if self.consented else {
                "status": "authorizing"
            }
        if step == "projects":
            return 200, {
                "projects": []
                if self.mode in ("denied-list", "empty-list", "no-manual")
                else [{"project_id": "sigma-research-prod", "display_name": "Research"}],
                "discovery_status": "unavailable" if self.mode == "denied-list" else "complete",
                "manual_allowed": self.mode != "no-manual",
                "confirmation_required": True,
            }
        if step == "verify":
            assert body["project_id"] == "sigma-research-prod"
            return 200, {
                "project_id": body["project_id"],
                "location": "global",
                "validation": {
                    "iam": "verified",
                    "inference": "unverified",
                    "vertex_api": "enabled",
                    "billing": "enabled",
                },
            }
        if step == "catalog":
            return 200, {
                "project_id": body["project_id"],
                "location": "global",
                "models": []
                if self.mode == "empty-catalog"
                else [
                    {
                        "id": "gemini-3.7-flash",
                        "label": "Gemini 3.7 Flash",
                        "efforts": [{"id": "low", "label": "Low"}, {"id": "high", "label": "High"}],
                    }
                ],
            }
        if step == "commit-selection":
            assert body["model_id"] == "gemini-3.7-flash" and body["thinking_id"] == "low"
            assert body["expected_revision"] == str(self.revision)
            if self.mode == "catalog-rejected":
                receipt = {
                    "operation_id": body["operation_id"],
                    "status": "rejected",
                    "error_code": "catalog_unavailable",
                }
                self.receipts[body["operation_id"]] = ((method, path, deepcopy(body)), receipt)
                return 200, receipt
            self.pair = deepcopy(body)
            self.connections[GEMINI] = self.gemini
            slot = body.get("slot", "primary")
            self.selected[slot] = GEMINI
            self.preferences[slot, GEMINI] = (body["model_id"], body["thinking_id"], 2)
            self.models[GEMINI] = [("gemini-3.7-flash", "Gemini 3.7 Flash")]
            self.revision += 1
            receipt = {
                "operation_id": body["operation_id"],
                "status": "applied",
                "connection_id": GEMINI,
                "revision": str(self.revision),
            }
            self.receipts[body["operation_id"]] = ((method, path, deepcopy(body)), receipt)
            return 200, receipt
        if step == "cancel":
            return 200, {"cancelled": True}
        raise AssertionError((method, path))


def main():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get(
                "SIGMA_BROWSER_EXECUTABLE", playwright.chromium.executable_path
            ),
            headless=True,
        )
        try:
            for mode in (
                "normal",
                "resume",
                "busy-start",
                "replaced-resume",
                "conflict",
                "denied-list",
                "empty-list",
                "no-manual",
                "empty-catalog",
                "catalog-rejected",
            ):
                fixture = RecoveryFixture(mode)
                context = browser.new_context(service_workers="block")

                def route(request_route, _request, fixture=fixture):
                    url = urlsplit(request_route.request.url)
                    if url.netloc == "accounts.google.com":
                        if url.path == "/fixture-consent":
                            fixture.consented = True
                            request_route.fulfill(content_type="text/html", body="Return to SIGMA")
                        else:
                            request_route.fulfill(
                                content_type="text/html",
                                body="<button onclick=\"location.href='/fixture-consent'\">Use fixture Google account</button>",
                            )
                    elif url.netloc == urlsplit(UI).netloc:
                        if url.path.startswith("/api/"):
                            fixture.route(request_route)
                        else:
                            request_route.continue_()
                    else:
                        raise AssertionError("Unexpected outbound request")

                context.route("**/*", route)
                page = context.new_page()
                page.goto(UI + "/tests/dual-pmt-settings.html")
                page.get_by_role("button", name="Open provider fixture").click()
                dialog = page.get_by_role("dialog", name="Model provider")
                dialog.get_by_role("combobox", name="Provider", exact=True).click()
                page.get_by_role("option", name="Gemini", exact=True).click()
                before = fixture.readback()
                if mode == "normal":
                    with page.expect_popup() as opened:
                        dialog.get_by_role("button", name="Connect", exact=True).click()
                    popup = opened.value
                    popup.get_by_role("button", name="Use fixture Google account").click()
                else:
                    dialog.get_by_role("button", name="Connect", exact=True).click()
                if mode == "conflict":
                    expect(dialog.get_by_role("alert")).to_contain_text("original SIGMA window")
                    expect(dialog.get_by_role("alert")).not_to_contain_text("SECRET")
                    assert fixture.calls["start"] == 1 and fixture.calls["resume"] == 0
                elif mode == "replaced-resume":
                    expect(dialog.get_by_role("alert")).to_contain_text(
                        "staged Google grant expired"
                    )
                    assert fixture.calls["start"] == 1 and fixture.calls["resume"] == 1
                    assert fixture.calls["projects"] == 0
                else:
                    expect(dialog.get_by_text("gemini@example.invalid", exact=True)).to_be_visible()
                    if mode in ("denied-list", "empty-list", "no-manual"):
                        alert = dialog.get_by_role("alert")
                        expect(alert).to_contain_text(
                            "could not be listed"
                            if mode == "denied-list"
                            else "No accessible Google Cloud projects"
                        )
                        expect(
                            dialog.get_by_role("combobox", name="Google Cloud project")
                        ).to_have_count(0)
                        expect(
                            dialog.get_by_role("textbox", name="Google Cloud project ID")
                        ).to_have_count(0)
                        expect(
                            dialog.get_by_text("Gemini connection not completed.", exact=True)
                        ).to_be_visible()
                        expect(
                            dialog.get_by_role("button", name="Change account", exact=True)
                        ).to_be_enabled()
                        assert (
                            fixture.calls["verify"]
                            == fixture.calls["catalog"]
                            == fixture.calls["commit-selection"]
                            == 0
                        )
                        assert fixture.readback() == before
                        expect(
                            dialog.get_by_role("tab", name="Secondary", exact=True)
                        ).to_be_enabled()
                        manual = dialog.get_by_role("button", name="Enter project ID manually")
                        if mode == "no-manual":
                            expect(manual).to_have_count(0)
                            # The account chooser recovers a usable project without
                            # publishing or verifying the failed account.
                            fixture.mode = "resume"
                            dialog.get_by_role("button", name="Change account", exact=True).click()
                            expect(
                                dialog.get_by_role("combobox", name="Gemini Model", exact=True)
                            ).to_be_enabled()
                            assert fixture.calls["cancel"] == 1
                        else:
                            expect(manual).to_be_enabled()
                            manual.click()
                            dialog.get_by_role("textbox", name="Google Cloud project ID").fill(
                                "sigma-research-prod"
                            )
                    if mode == "empty-catalog":
                        expect(dialog.get_by_role("alert")).to_contain_text("No compatible Gemini")
                    else:
                        model = dialog.get_by_role("combobox", name="Gemini Model", exact=True)
                        expect(model).to_be_enabled()
                        assert (
                            fixture.readback() == before and fixture.calls["commit-selection"] == 0
                        )
                        model.click()
                        page.get_by_role("option", name="Gemini 3.7 Flash", exact=True).click()
                        dialog.get_by_role("combobox", name="Gemini Thinking", exact=True).click()
                        page.get_by_role("option", name="Low", exact=True).click()
                        if mode == "catalog-rejected":
                            expect(dialog.get_by_role("alert")).to_contain_text(
                                "Selection was rejected"
                            )
                            assert fixture.readback() == before
                            pending_journals = page.evaluate(
                                "Object.keys(sessionStorage).filter("
                                "k => k.startsWith('sigma.provider-operation.')).length"
                            )
                            assert pending_journals == 0
                        else:
                            expect(
                                dialog.get_by_role("combobox", name="Model", exact=True)
                            ).to_have_attribute("data-value", "gemini-3.7-flash")
                        assert fixture.calls["commit-selection"] == 1 and fixture.calls[
                            "start"
                        ] == (2 if mode == "no-manual" else 1)
                        assert fixture.selected["secondary"] == (
                            before.secondary.connection_id if before.secondary else None
                        )
                assert not fixture.errors, fixture.errors
                if mode in ("empty-catalog", "conflict", "replaced-resume"):
                    assert fixture.readback() == before and fixture.calls["commit-selection"] == 0
                context.close()
                print("PASS Gemini recovery:", mode)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
