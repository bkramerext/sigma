"""Real Chrome acceptance for transactional project types and deleted-type recovery."""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import expect, sync_playwright

BASE_URL = os.environ.get("SIGMA_BROWSER_BASE_URL", "http://127.0.0.1:5173").rstrip("/")
FIXTURE_URL = os.environ.get("SIGMA_BROWSER_FIXTURE_URL", "http://127.0.0.1:8026").rstrip("/")
EVIDENCE = Path("docs/evaluations/t436/evidence")
EVIDENCE.mkdir(parents=True, exist_ok=True)


def project(page, title: str, type_id: str) -> dict:
    created = page.evaluate(
        """async ({title, typeId}) => {
          const response = await fetch('/api/projects/create', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({title, problem: 'Preserve the saved type context.', investigation_type: typeId})});
          return {status: response.status, body: await response.json()};
        }""",
        {"title": title, "typeId": type_id},
    )
    assert created["status"] == 201, created["body"]
    result = created["body"]
    strategy = page.evaluate(
        """async ({path}) => {
          const response = await fetch('/api/projects/strategies', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({path, title: 'Inspect', approach: 'Inspect the saved research evidence.'})});
          return {status: response.status, body: await response.json()};
        }""",
        {"path": result["path"]},
    )
    assert strategy["status"] == 201, strategy["body"]
    return result


def open_project(page, project_path: str) -> None:
    page.goto(f"{BASE_URL}/project?path={quote(project_path, safe='')}")


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(
        executable_path=os.environ.get(
            "SIGMA_BROWSER_EXECUTABLE",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ),
        headless=True,
    )
    page = browser.new_page(viewport={"width": 1440, "height": 1000})
    errors: list[str] = []
    api_requests: list[tuple[str, dict | None]] = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def observe_request(request) -> None:
        if "/api/" not in request.url:
            return
        payload = json.loads(request.post_data) if request.post_data else None
        api_requests.append((request.url, payload))

    page.on("request", observe_request)

    # Vite must proxy ordinary requests and live presence to the real fixture.
    # Avoid buffering every request in a second APIRequestContext; retain the
    # explicit paper failure/recovery routes below and direct API assertions.
    via_ui = page.request.get(f"{BASE_URL}/api/project-types")
    direct = page.request.get(f"{FIXTURE_URL}/api/project-types")
    assert via_ui.ok and direct.ok
    assert via_ui.json() == direct.json(), "Vite is not using the fixture catalog"
    page.goto(BASE_URL)
    page.evaluate(
        "window.__projectTypeConfirmations = []; window.confirm = message => { window.__projectTypeConfirmations.push(String(message)); return true; }"
    )

    # Approved Home layout: About and Settings share the first left row,
    # Model is immediately below About, and Google/ChatGPT form the right column.
    grid = page.locator(".home-account-grid")
    expect(grid).to_be_visible()
    expect(grid.locator(".home-about-button")).to_have_text("About SIGMA")
    assert grid.evaluate("node => getComputedStyle(node).gridTemplateAreas") == (
        '"model-column identity"'
    )
    about_rect = grid.locator(".home-about-button").bounding_box()
    settings_rect = grid.locator(".home-settings-pill").bounding_box()
    google_rect = grid.locator(".project-google-signin").first.bounding_box()
    chatgpt_rect = grid.locator(".api-connection > summary").first.bounding_box()
    assert about_rect and settings_rect and google_rect and chatgpt_rect
    model_pill = grid.get_by_role("button", name="Model", exact=False)
    expect(model_pill).to_be_visible()
    expect(model_pill).to_be_enabled(timeout=15000)
    assert "cycle" in (model_pill.get_attribute("data-tooltip") or "").lower()
    # Wait for fonts and layout to settle before checking subpixel alignment.
    # This still enforces the same 3px requirement; it does not relax it.
    page.evaluate("() => document.fonts.ready")
    page.wait_for_function(
        """() => {
        const about = document.querySelector(".home-account-grid .home-about-button");
        const model = document.querySelector(".home-account-grid .global-model-pill");
        return !!about && !!model &&
            Math.abs(about.getBoundingClientRect().left - model.getBoundingClientRect().left) < 3;
    }""",
        timeout=7000,
    )
    # Compare positions from the same layout frame, not before/after font loading.
    about_rect = grid.locator(".home-about-button").bounding_box()
    settings_rect = grid.locator(".home-settings-pill").bounding_box()
    google_rect = grid.locator(".project-google-signin").first.bounding_box()
    chatgpt_rect = grid.locator(".api-connection > summary").first.bounding_box()
    model_rect = model_pill.bounding_box()
    assert about_rect and settings_rect and google_rect and chatgpt_rect and model_rect
    assert abs(model_rect["x"] - about_rect["x"]) < 3
    assert model_rect["y"] >= about_rect["y"] + about_rect["height"]
    assert settings_rect["x"] >= about_rect["x"] + about_rect["width"]
    assert abs(settings_rect["y"] - about_rect["y"]) < 3
    assert google_rect["x"] >= model_rect["x"] + model_rect["width"]
    assert chatgpt_rect["x"] >= model_rect["x"] + model_rect["width"]
    assert abs(model_rect["y"] - chatgpt_rect["y"]) < 3
    # Match Project's 12px row spacing in both Home pill columns.
    home_model_gap = model_rect["y"] - (about_rect["y"] + about_rect["height"])
    home_identity_gap = chatgpt_rect["y"] - (google_rect["y"] + google_rect["height"])
    assert abs(home_model_gap - 12) <= 1, home_model_gap
    assert abs(home_identity_gap - 12) <= 1, home_identity_gap
    # Home's full control group must sit the same distance from the right
    # viewport edge as from the top, without moving any pill separately.
    home_insets = page.evaluate(
        """() => {
          const google = document.querySelector('.home-account-grid .project-google-signin');
          const bounds = google?.getBoundingClientRect();
          if (!bounds) return null;
          return { top: bounds.top, right: innerWidth - bounds.right };
        }"""
    )
    assert home_insets is not None
    assert abs(home_insets["top"] - home_insets["right"]) <= 3, home_insets
    # The Home and Project headers share the same pill dimensions, with
    # Admin (when present) extending only the left side of Home's first row.
    home_pill_geometry = {
        "about_height": about_rect["height"],
        "settings_height": settings_rect["height"],
        "google_height": google_rect["height"],
        "chatgpt_height": chatgpt_rect["height"],
        "model_height": model_rect["height"],
        "google_width": google_rect["width"],
        "chatgpt_width": chatgpt_rect["width"],
        "model_width": model_rect["width"],
        "model_gap": home_model_gap,
        "identity_gap": home_identity_gap,
    }

    # Settings is a HEADER pill, not a square copper project-list icon.
    # Its hover appearance must match About without changing either pill's box.
    def hover_style(selector):
        pill = grid.locator(selector)
        pill.hover()
        page.wait_for_timeout(200)  # Allow SIGMA's 120–150ms hover transition.
        return pill.evaluate(
            """node => {
              const css = getComputedStyle(node);
              return {
                color: css.color,
                background: css.backgroundColor,
                backgroundImage: css.backgroundImage,
                borderColor: css.borderTopColor,
                radius: css.borderTopLeftRadius,
                shadow: css.boxShadow,
              };
            }"""
        )

    about_hover = hover_style(".home-about-button")
    settings_hover = hover_style(".home-settings-pill")
    assert settings_hover == about_hover, {
        "about": about_hover,
        "settings": settings_hover,
    }
    assert settings_hover["backgroundImage"] == "none", settings_hover
    assert settings_hover["radius"] != "4px", settings_hover
    # Project About's approved copper-brown fill is the SINGLE hover reference
    # for every visible Home pill, not only Settings.
    for selector in (
        ".administrator-settings-link",
        ".global-model-pill",
        ".project-google-signin",
        ".api-connection > summary",
    ):
        pill = grid.locator(selector)
        if pill.count() and pill.is_enabled():
            actual = hover_style(selector)
            for property_name in ("background", "backgroundImage", "borderColor", "shadow"):
                assert actual[property_name] == about_hover[property_name], {
                    "pill": selector,
                    "property": property_name,
                    "expected": about_hover,
                    "actual": actual,
                }
    assert about_hover["background"] == "rgb(58, 41, 28)", about_hover

    # The restored pill cycles user-wide defaults (not project settings),
    # prompting before a cost-tier increase and preserving unrelated limits.
    original_model_settings = page.request.get(
        f"{FIXTURE_URL}/api/user-preferences/research-settings"
    ).json()
    expect(model_pill).to_be_enabled(timeout=15000)
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/user-preferences/research-settings")
            and response.request.method == "PUT"
        )
    ):
        # The pill has distinct click regions: upper half cycles model, lower half cycles thinking.
        # A centered Playwright click would change thinking rather than the model.
        model_pill.click(position={"x": 10, "y": 8})
        cost_confirmation = page.locator(".global-model-confirm-popover")
        if cost_confirmation.is_visible():
            cost_confirmation.get_by_role("button", name="Confirm").click()
    changed_model_settings = page.request.get(
        f"{FIXTURE_URL}/api/user-preferences/research-settings"
    ).json()
    assert changed_model_settings["ai_model"] != original_model_settings["ai_model"]
    assert changed_model_settings["limits"] == original_model_settings["limits"]
    restore_response = page.request.put(
        f"{FIXTURE_URL}/api/user-preferences/research-settings",
        data={
            key: original_model_settings[key]
            for key in (
                "limits",
                "ai_model",
                "reasoning_effort",
                "show_advanced_outcome_details",
            )
        },
    )
    assert restore_response.ok
    page.evaluate("window.dispatchEvent(new Event('sigma-global-settings-saved'))")

    # The import entry point describes importing, while the action remains Upload.
    import_action = page.get_by_role("button", name="Import project", exact=True)
    expect(import_action).to_have_attribute("data-tooltip", "Import project")
    import_action.click()
    import_dialog = page.get_by_role("dialog", name="Import Project", exact=True)
    expect(import_dialog).to_be_visible()
    expect(import_dialog.get_by_role("button", name="Upload", exact=True)).to_be_disabled()
    import_dialog.get_by_role("button", name="Cancel upload", exact=True).click()
    expect(import_dialog).not_to_be_visible()

    # A new project inherits personal Model/Thinking, not its own editable pair.
    page.get_by_role("button", name="New project", exact=True).click()
    new_dialog = page.get_by_role("dialog", name="New Project")
    expect(new_dialog).to_be_visible()
    assert new_dialog.get_by_role("combobox", name="Model", exact=True).count() == 0
    assert new_dialog.locator(".settings-model-row").count() == 0
    # Create requires a title, a non-blank Research Subject, and a selected
    # project type; Desired Outcomes and Paper Requirements stay optional.
    create = new_dialog.get_by_role("button", name="Create", exact=True)
    expect(
        new_dialog.get_by_text(
            "Project name, Research category, and Research Subject are required",
            exact=False,
        )
    ).to_be_visible()
    expect(create).to_be_disabled()
    new_dialog.locator("#project-name").fill("New project validation")
    expect(create).to_be_disabled()
    new_dialog.locator("#project-problem").fill("Check creation requirements")
    expect(create).to_be_disabled()
    new_dialog.locator("#project-mode").click()
    page.get_by_role("listbox", name="Research category").get_by_role("option").first.click()
    expect(create).to_be_enabled()
    new_dialog.locator("#project-problem").fill("  ")
    expect(create).to_be_disabled()
    new_dialog.locator("#project-problem").fill("Check creation requirements")
    expect(create).to_be_enabled()
    new_dialog.get_by_role("button", name="Cancel project settings").click()
    expect(new_dialog).not_to_be_visible()

    # User Settings is the authoritative second tab for both header pills.
    page.get_by_role("button", name="Settings", exact=True).click()
    user_dialog = page.get_by_role("dialog", name="User Settings")
    tabs = user_dialog.get_by_role("tab")
    assert tabs.nth(1).inner_text() == "Model"
    tabs.nth(1).click()
    model_choice = user_dialog.get_by_role("combobox", name="Model", exact=True)
    thinking_choice = user_dialog.get_by_role("combobox", name="Thinking", exact=True)
    expect(model_choice).to_be_visible()
    expect(thinking_choice).to_be_visible()
    model_choice.click()
    model_options = page.get_by_role("listbox", name="Model", exact=True)
    expect(model_options.get_by_role("option").filter(has_text="GPT-6-Luna · $")).to_be_visible()
    expect(model_options.get_by_role("option").filter(has_text="GPT-6.1-Sol · $$")).to_be_visible()
    expect(model_options.get_by_role("option").filter(has_text="GPT-6-Astra · $$$")).to_be_visible()
    page.keyboard.press("Escape")
    thinking_choice.click()
    expect(page.get_by_role("listbox", name="Thinking")).to_be_visible()
    page.keyboard.press("Escape")
    user_dialog.get_by_role("button", name="Close Settings").click()
    expect(user_dialog).not_to_be_visible()

    # A visible test host avoids the default Samples tab hiding Saved's
    # animations. Compare the CSSAnimation timeline anchors directly.
    page.emulate_media(reduced_motion="no-preference")
    page.evaluate("""() => {
        const host = document.createElement('div');
        host.id = 'pulse-sync-test-host';
        host.className = 'home-recents';
        host.style.cssText = 'position:fixed;top:65px;left:25px;display:block;width:80px;height:24px;pointer-events:none';
        document.querySelector('.home-page').appendChild(host);
        const green = document.createElement('span');
        green.id = 'pulse-sync-green';
        green.className = 'research-running-indicator';
        host.appendChild(green);
    }""")
    page.wait_for_timeout(100)
    page.evaluate("""() => {
        const yellow = document.createElement('span');
        yellow.id = 'pulse-sync-yellow';
        yellow.className = 'research-running-indicator paper-queued-indicator';
        document.getElementById('pulse-sync-test-host').appendChild(yellow);
    }""")
    page.wait_for_timeout(300)
    pulse_state = page.evaluate("""() => {
        const nodes = ['pulse-sync-green', 'pulse-sync-yellow'].map(id => document.getElementById(id));
        return nodes.map(node => ({
            animationName: getComputedStyle(node).animationName,
            animations: node.getAnimations().map(a => ({name: a.animationName, startTime: a.startTime}))
        }));
    }""")
    green, yellow = pulse_state
    assert green["animationName"] == yellow["animationName"] == "research-running-heartbeat", (
        pulse_state
    )
    assert green["animations"] and yellow["animations"], pulse_state
    assert green["animations"][0]["startTime"] == yellow["animations"][0]["startTime"] == 0, (
        pulse_state
    )
    page.evaluate("document.getElementById('pulse-sync-test-host').remove()")

    # Global Settings now auto-saves validated edits. Its header has no
    # Save button; an explicit Close also flushes any pending valid changes.
    settings = page.get_by_role("button", name="Settings", exact=True)
    settings.click()
    dialog = page.get_by_role("dialog", name="User Settings")
    expect(dialog).to_be_visible()
    expect(dialog.locator("header").get_by_role("button", name="Save")).to_have_count(0)
    expect(dialog.get_by_role("heading", name="User Settings", exact=True)).to_be_visible()
    dialog.get_by_role("tab", name="Limits", exact=True).click()
    expect(dialog.locator("#sigma-global-concurrent")).to_be_visible()
    expect(dialog.locator("#sigma-global-duration")).to_be_visible()
    expect(dialog.locator("#sigma-global-input")).to_be_visible()
    expect(dialog.locator("#sigma-global-cost")).to_be_visible()
    expect(dialog.get_by_label("Research rounds", exact=True)).to_have_count(0)
    expect(dialog.get_by_label("Turns per round", exact=True)).to_have_count(0)
    expect(dialog.locator(".sigma-limit-calculation")).to_have_count(0)
    turns = dialog.get_by_label("Turns", exact=True)
    expect(turns).to_be_visible()
    initial_turns = turns.input_value()
    updated_turns = "9" if initial_turns != "9" else "8"
    settings_url = f"{FIXTURE_URL}/api/user-preferences/research-settings"

    def settings_put(response):
        return response.url.endswith("/api/user-preferences/research-settings") and (
            response.request.method == "PUT"
        )

    with page.expect_response(settings_put, timeout=15000):
        turns.fill(updated_turns)
        turns.press("Tab")
    assert page.request.get(settings_url).json()["default_turn_limit"] == int(updated_turns)
    expect(turns).to_be_enabled()
    with page.expect_response(settings_put, timeout=15000):
        turns.fill(initial_turns)
        turns.press("Tab")
    assert page.request.get(settings_url).json()["default_turn_limit"] == int(initial_turns)
    expect(turns).to_be_enabled()

    # Transient invalid text is local, quiet, and never a persistence payload.
    baseline = page.request.get(settings_url).json()
    concurrent = dialog.locator("#sigma-global-concurrent")
    duration = dialog.locator("#sigma-global-duration")
    input_ceiling = dialog.locator("#sigma-global-input")
    cost_ceiling = dialog.locator("#sigma-global-cost")
    for field, invalid in (
        (turns, ""),
        (turns, "1201"),
        (turns, "1.5"),
        (concurrent, "11"),
        (concurrent, ""),
        (input_ceiling, "4095"),
        (cost_ceiling, "101"),
    ):
        previous = field.input_value()
        field.fill(invalid)
        expect(dialog.get_by_role("alert")).to_have_count(0)
        field.press("Tab")
        expect(field).to_have_value(previous)
        expect(dialog.get_by_role("alert")).to_have_count(0)
    if duration.get_attribute("readonly") is None:
        previous_duration = duration.input_value()
        duration.fill("")
        duration.press("Tab")
        expect(duration).to_have_value(previous_duration)

    # Explicit Unlimited is still meaningful, subject to the backend rule
    # that a finite token limit requires a finite cost limit.
    previous_input = input_ceiling.input_value()
    previous_cost = cost_ceiling.input_value()
    finite_input = "8192" if previous_input != "8192" else "16384"
    if not previous_cost:
        input_ceiling.fill(finite_input)
        input_ceiling.press("Tab")
        expect(input_ceiling).to_have_value(previous_input)
        expect(dialog.get_by_role("alert")).to_have_count(0)
        with page.expect_response(settings_put, timeout=15000) as response:
            cost_ceiling.fill("5")
            cost_ceiling.press("Tab")
        assert response.value.ok, response.value.text()
        expect(cost_ceiling).to_be_enabled()
    with page.expect_response(settings_put, timeout=15000) as response:
        input_ceiling.fill(finite_input)
        input_ceiling.press("Tab")
    assert response.value.ok, response.value.text()
    saved_limits = page.request.get(settings_url).json()["limits"]
    assert saved_limits["maximum_input_tokens_per_session"] == int(finite_input)
    expect(input_ceiling).to_be_enabled()
    finite_cost = cost_ceiling.input_value()
    cost_ceiling.fill("")
    cost_ceiling.press("Tab")
    expect(cost_ceiling).to_have_value(finite_cost)
    expect(dialog.get_by_role("alert")).to_have_count(0)
    with page.expect_response(settings_put, timeout=15000) as response:
        input_ceiling.fill("")
        input_ceiling.press("Tab")
    assert response.value.ok, response.value.text()
    saved_limits = page.request.get(settings_url).json()["limits"]
    assert saved_limits["maximum_input_tokens_per_session"] is None
    expect(input_ceiling).to_be_enabled()
    if previous_input:
        with page.expect_response(settings_put, timeout=15000):
            input_ceiling.fill(previous_input)
            input_ceiling.press("Tab")
        expect(input_ceiling).to_be_enabled()
    if not previous_cost:
        with page.expect_response(settings_put, timeout=15000):
            cost_ceiling.fill("")
            cost_ceiling.press("Tab")
        expect(cost_ceiling).to_be_enabled()

    # Waiting past the autosave debounce must not save an empty required field.
    turns.fill("")
    page.wait_for_timeout(800)
    expect(turns).to_have_value("")
    expect(dialog.get_by_role("alert")).to_have_count(0)
    assert page.request.get(settings_url).json() == baseline

    # The exact screenshot failure: leave Limits with an invalid value and
    # close from Preferences, while an independent valid change still saves.
    dialog.get_by_role("tab", name="Preferences").click()
    advanced = dialog.get_by_label("Show advanced Outcome details")
    before_advanced = advanced.is_checked()
    with page.expect_response(settings_put, timeout=15000):
        advanced.set_checked(not before_advanced)
        dialog.get_by_role("button", name="Close Settings").click()
    expect(dialog).not_to_be_visible()
    after = page.request.get(settings_url).json()
    assert after["limits"] == baseline["limits"]
    assert after["default_turn_limit"] == baseline["default_turn_limit"]
    assert after["show_advanced_outcome_details"] != before_advanced
    settings.click()
    dialog = page.get_by_role("dialog", name="User Settings")
    advanced = dialog.get_by_label("Show advanced Outcome details")
    with page.expect_response(settings_put, timeout=15000):
        advanced.set_checked(before_advanced)
    dialog.get_by_role("tab", name="Limits").click()
    expect(turns).to_be_enabled()

    # Escape and X must flush a valid pending edit, but discard a bad one.
    turns.fill(updated_turns)
    with page.expect_response(settings_put, timeout=15000):
        turns.press("Escape")
    expect(dialog).not_to_be_visible()
    assert page.request.get(settings_url).json()["default_turn_limit"] == int(updated_turns)
    settings.click()
    dialog = page.get_by_role("dialog", name="User Settings")
    expect(turns).to_have_value(updated_turns)
    turns.fill(initial_turns)
    with page.expect_response(settings_put, timeout=15000):
        dialog.get_by_role("button", name="Close Settings").click()
    expect(dialog).not_to_be_visible()
    settings.click()
    dialog = page.get_by_role("dialog", name="User Settings")
    expect(turns).to_have_value(initial_turns)
    concurrent.fill("11")
    dialog.get_by_role("button", name="Close Settings").click()
    expect(dialog).not_to_be_visible()
    assert page.request.get(settings_url).json() == baseline
    settings.click()
    dialog = page.get_by_role("dialog", name="User Settings")
    expect(turns).to_have_value(initial_turns)
    for tab in ("Preferences", "Research Ethos", "Project Types"):
        dialog.get_by_role("tab", name=tab, exact=True).click()
        expect(dialog).to_be_visible()
    common = dialog.locator(".pt-common-references")
    original = page.request.get(f"{FIXTURE_URL}/api/project-types").json()
    common_count = sum(len(refs) for refs in original["common_references"].values())
    assert common_count == 12
    expect(common.locator(".pt-reference-link")).to_have_count(common_count)
    expect(common.locator(".pt-reference-toggle[aria-pressed='true']")).to_have_count(common_count)
    assert original["revision"]

    # An incomplete custom type must not strand the entire Settings dialog.
    dialog.get_by_role("button", name="New project type").click()
    dialog.get_by_role("tab", name="Preferences").click()
    dialog.get_by_role("button", name="Close Settings").click()
    expect(dialog).not_to_be_visible()
    assert (
        page.request.get(f"{FIXTURE_URL}/api/project-types").json()["revision"]
        == original["revision"]
    )
    settings.click()
    dialog = page.get_by_role("dialog", name="User Settings")
    dialog.get_by_role("tab", name="Project Types").click()

    def project_types_put(response):
        return response.url.endswith("/api/project-types") and response.request.method == "PUT"

    # Toggle a curated reference, verify automatic persistence, then restore.
    with page.expect_response(project_types_put, timeout=15000):
        common.locator(".pt-reference-toggle[aria-pressed='true']").first.click()
    expect(common.locator(".pt-reference-toggle[aria-pressed='false']")).to_have_count(1)
    with page.expect_response(project_types_put, timeout=15000):
        common.locator(".pt-reference-toggle[aria-pressed='false']").first.click()
    expect(common.locator(".pt-reference-toggle[aria-pressed='false']")).to_have_count(0)
    assert (
        page.request.get(f"{FIXTURE_URL}/api/project-types").json()["revision"]
        != original["revision"]
    )

    # Blank inline reference edits cancel on blur. Valid links save without
    # exposing an obsolete dialog-level Save control.
    common_new = common.get_by_role("button", name="New reference", exact=True).first
    common_new.click()
    reference_input = common.get_by_label("Research reference URL 3")
    expect(reference_input).to_have_value("")
    reference_input.press("Tab")
    expect(reference_input).to_have_count(0)
    expect(common.locator(".pt-reference-link")).to_have_count(common_count)
    common_new.click()
    reference_input = common.get_by_label("Research reference URL 3")
    with page.expect_response(project_types_put, timeout=15000):
        reference_input.fill("https://example.org/shared-research-standard")
        reference_input.press("Tab")
    expect(common.locator(".pt-reference-link")).to_have_count(common_count + 1)
    new_entry = common.locator(".pt-reference-entry").nth(2)
    expect(new_entry.get_by_role("button", name="Remove reference")).to_be_visible()
    with page.expect_response(project_types_put, timeout=15000):
        new_entry.get_by_role("button", name="Remove reference").click()
    expect(common.locator(".pt-reference-link")).to_have_count(common_count)

    # New custom types are validated before persistence. The placeholder
    # carries no paid icon generation and the derived type copies its parent.
    dialog.locator(".project-types-section-heading").first.get_by_role(
        "button", name="New project type"
    ).click()
    parent = dialog.locator(".project-types-body > section").first.locator(
        ".project-type-card[open]"
    )
    expect(parent.get_by_role("button", name="Generate icon")).to_have_count(0)
    parent.get_by_label("Name").fill("CI Browser Parent")
    parent.get_by_label("Scope").fill("Shared research scope")
    with page.expect_response(project_types_put, timeout=15000):
        parent.get_by_label("Scope").press("Tab")
    catalog = page.request.get(f"{FIXTURE_URL}/api/project-types").json()
    parent_record = next(
        item for item in catalog["project_types"] if item["name"] == "CI Browser Parent"
    )
    assert parent_record["scope"] == "Shared research scope"
    assert parent_record["icon"]["key"] == "placeholder"

    dialog.locator(".project-types-section-heading").first.get_by_role(
        "button", name="New project type"
    ).click()
    child = dialog.locator(".project-types-body > section").first.locator(
        ".project-type-card[open]"
    )
    child.get_by_label("Name").fill("CI Browser Derived")
    child.get_by_role("combobox", name="Based on project type").click()
    expect(page.get_by_role("listbox", name="Based on")).to_be_visible()
    # The menu escapes the modal's scrollport: clicking ordinary dialog
    # content outside the floating list must dismiss it, not trap focus.
    dialog.get_by_role("heading", name="Built-in project types").click()
    expect(page.get_by_role("listbox", name="Based on")).to_have_count(0)
    child.get_by_role("combobox", name="Based on project type").click()
    child.get_by_role("option", name="CI Browser Parent").click()
    with page.expect_response(project_types_put, timeout=15000):
        child.get_by_label("Scope").fill("Independent derived scope")
        child.get_by_label("Scope").press("Tab")
    catalog = page.request.get(f"{FIXTURE_URL}/api/project-types").json()
    child_record = next(
        item for item in catalog["project_types"] if item["name"] == "CI Browser Derived"
    )
    assert child_record["based_on"] == parent_record["id"]
    assert child_record["scope"] == "Independent derived scope"
    assert child_record["icon"]["key"] == "placeholder"

    # Settings remain responsive on mobile, preserve the user's tab, and
    # must close without a Save button.
    page.set_viewport_size({"width": 390, "height": 844})
    bounds = dialog.bounding_box()
    assert bounds and 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= 390, bounds
    page.screenshot(path=str(EVIDENCE / "types-mobile.png"), full_page=True)
    dialog.get_by_role("tab", name="Preferences").click()
    unattended = dialog.get_by_label("Allow unattended background execution")
    before_unattended = unattended.is_checked()
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/user-preferences/unattended-execution")
            and response.request.method == "PUT"
        ),
        timeout=15000,
    ):
        unattended.set_checked(not before_unattended)
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/user-preferences/unattended-execution")
            and response.request.method == "PUT"
        ),
        timeout=15000,
    ):
        unattended.set_checked(before_unattended)
    dialog.get_by_role("button", name="Close Settings").click()
    expect(dialog).not_to_be_visible()
    settings.click()
    dialog = page.get_by_role("dialog", name="User Settings")
    expect(dialog.get_by_role("tab", name="Preferences")).to_have_attribute("aria-selected", "true")
    expect(dialog.locator("header").get_by_role("button", name="Save")).to_have_count(0)
    dialog.get_by_role("button", name="Close Settings").click()
    expect(dialog).not_to_be_visible()
    page.set_viewport_size({"width": 1440, "height": 1000})

    # Preserve deleted-type continuation and saved-paper recovery coverage.
    # The editor saves each valid custom type automatically before Close.
    types_button = settings
    parent_type = parent_record
    child_type = child_record

    types_button.click()
    dialog = page.get_by_role("dialog", name="User Settings")
    dialog.get_by_role("tab", name="Project Types").click()
    dialog.locator(".project-types-section-heading").first.get_by_role(
        "button", name="New project type"
    ).click()
    second_card = dialog.locator(".project-types-body > section").first.locator(
        ".project-type-card[open]"
    )
    second_card.get_by_label("Name").fill("CI Browser Second")
    with page.expect_response(project_types_put, timeout=15000):
        second_card.get_by_label("Scope").fill("Second saved scope")
        second_card.get_by_label("Scope").press("Tab")
    second_type = next(
        item
        for item in page.request.get(f"{FIXTURE_URL}/api/project-types").json()["project_types"]
        if item["name"] == "CI Browser Second"
    )
    dialog.get_by_role("button", name="Close Settings").click()

    affected = project(page, "Deleted custom parent", parent_type["id"])
    project(page, "Deleted second custom type", second_type["id"])
    types_button.click()
    dialog = page.get_by_role("dialog", name="User Settings")
    dialog.get_by_role("tab", name="Project Types").click()
    for type_name in ("CI Browser Parent", "CI Browser Second"):
        card = dialog.locator(f'.project-type-card:has(> summary strong:text-is("{type_name}"))')
        card.locator("summary").click()
        with page.expect_response(project_types_put, timeout=15000):
            card.get_by_role("button", name="Remove project type").click()
    confirmations = page.evaluate("window.__projectTypeConfirmations")
    assert any("CI Browser Parent" in text and "1 project" in text for text in confirmations)
    assert any("CI Browser Second" in text and "1 project" in text for text in confirmations)
    catalog_after_delete = page.request.get(f"{FIXTURE_URL}/api/project-types").json()[
        "project_types"
    ]
    assert all(
        item["id"] not in {parent_type["id"], second_type["id"]} for item in catalog_after_delete
    )
    derived = next(item for item in catalog_after_delete if item["id"] == child_type["id"])
    assert derived["based_on"] == parent_type["id"]
    assert derived["scope"] == "Independent derived scope"
    dialog.get_by_role("button", name="Close Settings").click()

    # This acceptance proves deleted-type recovery, not a long research run.
    # Bound the deterministic provider fixture to one Investigator/Skeptic pair
    # so slow CI runners cannot time out while executing unrelated turns.
    limits_url = f"{FIXTURE_URL}/api/projects/research-limits"
    current_limits = page.request.get(limits_url, params={"path": affected["path"]})
    assert current_limits.ok, current_limits.text()
    bounded_limits = {
        **current_limits.json(),
        "path": affected["path"],
        "scheduler_version": 2,
        "research_rounds": 1,
        "turns_per_round": 1,
        "model_calls": 2,
    }
    saved_limits = page.request.put(limits_url, data=bounded_limits)
    assert saved_limits.ok, saved_limits.text()
    # Use the actual global default rather than rewriting the outgoing request.
    turn_config = page.request.put(settings_url, data={"default_turn_limit": 2})
    assert turn_config.ok, turn_config.text()

    open_project(page, affected["path"])
    expect(page.get_by_role("heading", name="Deleted custom parent")).to_be_visible()
    expect(page.get_by_text("TITLE", exact=True)).to_be_visible()
    expect(page.get_by_text("Project type unavailable", exact=True).first).to_be_visible()
    expect(page.get_by_role("button", name="Export project")).to_be_visible()
    # The full header control group (including optional Admin) must be
    # centered vertically in the original header without moving its pills.
    page.set_viewport_size({"width": 1440, "height": 900})
    header_gaps = page.evaluate(
        """() => {
          const header = document.querySelector('.project-art-header');
          const group = header?.querySelector('.header-controls');
          if (!header || !group) return null;
          const h = header.getBoundingClientRect();
          const g = group.getBoundingClientRect();
          const style = getComputedStyle(header);
          return {
            top: g.top - h.top,
            bottom: h.bottom - g.bottom,
            verticalPadding: parseFloat(style.paddingTop) + parseFloat(style.paddingBottom),
            artSize: getComputedStyle(header, '::before').backgroundSize,
          };
        }"""
    )
    assert header_gaps is not None, "project header control group unavailable"
    assert abs(header_gaps["top"] - header_gaps["bottom"]) <= 2, header_gaps
    # Original 20px header top + 6px group inset: total 26px.
    assert abs(header_gaps["verticalPadding"] - 26) < 1, header_gaps
    assert header_gaps["artSize"] == "auto 155%", header_gaps
    controls = page.locator(".project-art-header .header-controls")
    project_rects = {
        "about": controls.locator(".about-action").bounding_box(),
        "settings": controls.locator(".project-global-settings-pill").bounding_box(),
        "google": controls.locator(
            ".project-identity-pill-stack > .project-google-signin"
        ).bounding_box(),
        "chatgpt": controls.locator(
            ".project-identity-pill-stack > .api-connection > summary"
        ).bounding_box(),
        "model": controls.locator(".global-model-pill").bounding_box(),
    }
    assert all(project_rects.values()), project_rects
    about, settings, google, chatgpt, model = (
        project_rects[key] for key in ("about", "settings", "google", "chatgpt", "model")
    )
    project_pill_geometry = {
        "about_height": about["height"],
        "settings_height": settings["height"],
        "google_height": google["height"],
        "chatgpt_height": chatgpt["height"],
        "model_height": model["height"],
        "google_width": google["width"],
        "chatgpt_width": chatgpt["width"],
        "model_width": model["width"],
        "model_gap": model["y"] - about["y"] - about["height"],
        "identity_gap": chatgpt["y"] - google["y"] - google["height"],
    }
    # Approved Home and Project artwork/control contexts give Model different
    # outer heights (40px vs 46px); that is not a pill-group alignment failure.
    # Keep the size expectations explicit without changing the approved UI.
    assert abs(home_pill_geometry["model_height"] - 40) <= 1, home_pill_geometry
    assert abs(project_pill_geometry["model_height"] - 46) <= 1, project_pill_geometry
    for key, home_value in home_pill_geometry.items():
        if key == "model_height":
            continue
        assert abs(project_pill_geometry[key] - home_value) <= 2, {
            "metric": key,
            "home": home_value,
            "project": project_pill_geometry[key],
        }

    # All interactive Project header pills use the same copper-brown hover
    # background as About; do not require disabled controls to change color.
    def project_hover_style(selector):
        pill = controls.locator(selector)
        pill.hover()
        page.wait_for_timeout(200)
        return pill.evaluate(
            """node => {
                const css = getComputedStyle(node);
                return {
                    background: css.backgroundColor,
                    backgroundImage: css.backgroundImage,
                    borderColor: css.borderTopColor,
                };
            }"""
        )

    reference = project_hover_style(".about-action")
    assert reference["background"] == "rgb(58, 41, 28)", reference
    for selector in (
        ".administrator-settings-link",
        ".project-global-settings-pill",
        ".project-google-signin",
        ".api-connection > summary",
        ".global-model-pill",
    ):
        pill = controls.locator(selector)
        if pill.count() and pill.is_enabled():
            actual = project_hover_style(selector)
            assert actual == reference, {
                "pill": selector,
                "expected": reference,
                "actual": actual,
            }
    with page.expect_download() as download_info:
        page.get_by_role("button", name="Export project").click()
        page.get_by_role("dialog", name="Export Project").get_by_role(
            "button", name="Download", exact=True
        ).click()
    exported = json.loads(Path(download_info.value.path()).read_text())
    snapshot = exported["files"]["project.json"]["project_type_snapshot"]
    assert snapshot["id"] == parent_type["id"] and snapshot["scope"] == "Shared research scope"

    # The warning copy and native modal depend on snapshot completeness. No
    # project configuration or session request is made before an explicit choice.
    page.set_viewport_size({"width": 390, "height": 844})
    page.screenshot(path=str(EVIDENCE / "deleted-project-mobile.png"), full_page=True)
    starts_before = len(
        [
            (url, payload)
            for url, payload in api_requests
            if url.endswith("/research-sessions/start")
        ]
    )
    configs_before = len(
        [(url, payload) for url, payload in api_requests if "/proposals/config?" in url]
    )
    play = page.locator(".sessions-pane-heading").get_by_role(
        "button", name="New session", exact=True
    )
    play.click()
    warning = page.get_by_role("alertdialog", name="Project type unavailable")
    expect(warning).to_be_visible()
    expect(warning.get_by_role("button", name="Continue with existing settings")).to_be_visible()
    expect(warning.get_by_role("button", name="Choose a replacement")).to_be_visible()
    page.keyboard.press("Escape")
    expect(warning).not_to_be_visible()
    expect(play).to_be_focused()
    play.click()
    expect(warning).to_be_visible()
    assert (
        len(
            [
                (url, payload)
                for url, payload in api_requests
                if url.endswith("/research-sessions/start")
            ]
        )
        == starts_before
    )
    assert (
        len([(url, payload) for url, payload in api_requests if "/proposals/config?" in url])
        == configs_before
    )
    page.screenshot(path=str(EVIDENCE / "missing-type-start-warning.png"), full_page=True)

    warning.get_by_role("button", name="Continue with existing settings").click()
    expect(warning).not_to_be_visible()
    start_button = page.locator(".sessions-pane-heading").get_by_role(
        "button", name="Start Session"
    )
    expect(start_button).to_be_visible(timeout=15000)
    expect(start_button).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    bounds = start_button.bounding_box()
    assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 390, bounds
    page.set_viewport_size({"width": 1440, "height": 1000})

    # The same Session Settings dialog is available before any start request.
    session_settings = page.locator(".sessions-pane-heading").get_by_role(
        "button", name="Session settings", exact=True
    )
    session_settings.click()
    draft = page.get_by_role("dialog", name="Session Settings")
    expect(draft).to_be_visible()
    expect(draft.get_by_label("Turns", exact=True)).to_have_value("2")
    draft.get_by_label("Turns", exact=True).fill("1")
    draft.get_by_role("button", name="Close Session Settings").click()
    expect(draft).not_to_be_visible()
    session_settings.click()
    expect(draft.get_by_label("Turns", exact=True)).to_have_value("1")
    draft.get_by_role("button", name="Close Session Settings").click()
    assert (
        len([url for url, _ in api_requests if url.endswith("/research-sessions/start")])
        == starts_before
    )
    start_button.click()
    row = page.locator(".session-row").filter(has_text="Session 1")
    expect(row).to_be_visible(timeout=15000)
    expect(row.locator(".session-status")).to_have_text("ended", timeout=60000)
    start_payloads = [
        payload for url, payload in api_requests if url.endswith("/research-sessions/start")
    ]
    assert len(start_payloads) == starts_before + 1, start_payloads
    assert start_payloads[-1]["continue_using_saved_type_settings"] is True, start_payloads[-1]
    assert start_payloads[-1]["session_settings"]["turn_limit"] == 1
    assert page.request.get(settings_url).json()["default_turn_limit"] == 2
    restored_turns = page.request.put(settings_url, data={"default_turn_limit": int(initial_turns)})
    assert restored_turns.ok, restored_turns.text()

    # A legacy default project is still importable/exportable, but the UI says
    # clearly that its incomplete snapshot requires an explicit replacement.
    legacy = project(page, "Legacy default project", "default")
    open_project(page, legacy["path"])
    expect(page.get_by_role("heading", name="Legacy default project")).to_be_visible()
    # The over-limit notice links directly to Project > Source Material.
    # Verify a collapsed parent and subsection are both revealed, scrolled
    # and focused; repeated navigation may not toggle the subsection shut.
    project_section = page.locator(".project-pane-heading").get_by_role(
        "button", name="Project", exact=True
    )
    source_section = page.get_by_role("button", name="Source Material", exact=True)
    if project_section.get_attribute("aria-expanded") == "false":
        project_section.click()
    if source_section.get_attribute("aria-expanded") == "true":
        source_section.click()
    project_section.click()
    expect(project_section).to_have_attribute("aria-expanded", "false")
    page.evaluate("window.dispatchEvent(new Event('sigma-reveal-source-material'))")
    expect(project_section).to_have_attribute("aria-expanded", "true")
    expect(source_section).to_have_attribute("aria-expanded", "true")
    expect(page.locator("#sigma-supplied-evidence-content")).to_be_visible()
    expect(source_section).to_be_focused()
    page.evaluate("window.dispatchEvent(new Event('sigma-reveal-source-material'))")
    expect(source_section).to_have_attribute("aria-expanded", "true")
    header = page.locator(".project-art-header")
    expect(header.get_by_role("button", name="About SIGMA")).to_have_text("About SIGMA")
    # New Paper offers three side-by-side underline actions (not an X), with
    # both controls vertically centered against the Paper heading.
    paper_header = page.locator(".papers-pane-heading")
    new_paper = paper_header.get_by_role("button", name="New paper")
    expect(new_paper).to_be_visible()
    expect(paper_header.get_by_role("button", name="Include in paper")).to_have_count(0)
    new_paper.click()
    settings_paper = paper_header.get_by_role("button", name="Paper settings", exact=True)
    expect(settings_paper).to_have_text("Settings")
    start_paper = paper_header.get_by_role("button", name="Start Paper", exact=False)
    cancel_paper = paper_header.get_by_role("button", name="Cancel", exact=True)
    expect(start_paper).to_be_visible()
    expect(cancel_paper).to_be_visible()
    assert paper_header.locator(".sigma-dialog-dismiss").count() == 0
    first_box = start_paper.bounding_box()
    second_box = cancel_paper.bounding_box()
    assert first_box and second_box
    assert abs(first_box["y"] - second_box["y"]) <= 2
    assert (
        abs(first_box["y"] + first_box["height"] / 2 - (second_box["y"] + second_box["height"] / 2))
        <= 2
    )
    for action in (settings_paper, start_paper, cancel_paper):
        assert (
            action.evaluate("(button) => getComputedStyle(button).textDecorationLine")
            == "underline"
        )
    cancel_paper.click()
    expect(new_paper).to_be_visible()

    # Include popup's dismiss X aligns to the actual outer popup corner,
    # not to the padded title row (which used to move it down and inward).
    new_paper.click()
    settings_paper.click()
    paper_options = page.get_by_role("dialog", name="Paper Settings", exact=True)
    expect(paper_options).to_be_visible()
    paper_close = paper_options.get_by_role("button", name="Close Paper Settings", exact=True)
    style = paper_options.get_by_role("combobox", name="Publication style")
    expect(style).to_be_visible()
    style.click()
    page.get_by_role("option", name="Report", exact=True).click()
    expect(style).to_have_text("Report")
    popup_box = paper_options.bounding_box()
    close_box = paper_close.bounding_box()
    assert popup_box and close_box
    assert (
        abs((popup_box["x"] + popup_box["width"]) - (close_box["x"] + close_box["width"]) - 11) <= 2
    ), (popup_box, close_box)
    assert abs(close_box["y"] - popup_box["y"] - 9) <= 2, (popup_box, close_box)
    attention = paper_options.get_by_role("combobox", name="Editorial attention")
    expect(attention).to_have_text("Local")
    attention.focus()
    attention.press("ArrowDown")
    expect(page.get_by_role("listbox", name="Editorial attention")).to_be_visible()
    page.get_by_role("option", name="Document").press("Enter")
    expect(attention).to_have_text("Document")
    expect(paper_options.get_by_text("Experimental.", exact=False)).to_be_visible()
    attention.click()
    page.get_by_role("option", name="Local").click()
    expect(paper_options.get_by_role("checkbox", name="Automatically score paper")).to_be_checked()
    paper_close.click()
    expect(paper_options).to_have_count(0)
    expect(settings_paper).to_be_focused()
    settings_paper.click()
    expect(style).to_have_text("Report")
    paper_close.click()
    cancel_paper.click()
    # Regression: editing the Project description swaps the toolbar pencil for
    # Save / Cancel and keeps those actions mounted after React re-renders.
    project_edit = page.locator(".project-pane-actions").get_by_role(
        "button", name="Edit project fields"
    )
    expect(project_edit).to_be_visible()
    project_edit.click()
    toolbar = page.locator(".project-pane-actions")
    save_project_fields = toolbar.get_by_role("button", name="Save", exact=True)
    expect(save_project_fields).to_be_visible()
    expect(save_project_fields).to_be_disabled()
    expect(toolbar.get_by_role("button", name="Cancel", exact=True)).to_be_visible()
    expect(toolbar.get_by_role("button", name="Edit project fields")).to_have_count(0)
    expect(page.get_by_role("textbox", name="Project title")).to_be_visible()
    # All four fields participate in dirty state, including reverting an edit.
    outcomes = page.get_by_role("textbox", name="Desired Outcomes")
    original_outcomes = outcomes.input_value()
    outcomes.fill(original_outcomes + " Temporary test edit.")
    expect(save_project_fields).to_be_enabled()
    outcomes.fill(original_outcomes)
    expect(save_project_fields).to_be_disabled()
    page.wait_for_timeout(300)
    expect(save_project_fields).to_be_disabled()
    expect(toolbar.get_by_role("button", name="Cancel", exact=True)).to_be_visible()
    toolbar.get_by_role("button", name="Cancel", exact=True).click()
    expect(project_edit).to_be_visible()

    expect(page.get_by_role("button", name="Project settings")).to_be_visible()
    assert header.get_by_role("button", name="Project Types").count() == 0

    with page.expect_download() as legacy_download:
        page.get_by_role("button", name="Export project").click()
        page.get_by_role("dialog", name="Export Project").get_by_role(
            "button", name="Download", exact=True
        ).click()
    legacy_export = json.loads(Path(legacy_download.value.path()).read_text())
    assert legacy_export["files"]["project.json"]["investigation_type"] == "default"
    assert legacy_export["files"]["project.json"]["project_type_snapshot"] is None
    play = page.locator(".sessions-pane-heading").get_by_role(
        "button", name="New session", exact=True
    )
    play.click()
    unsafe_warning = page.get_by_role("alertdialog", name="Project type unavailable")
    expect(unsafe_warning).to_be_visible()
    expect(unsafe_warning.get_by_text("does not have a complete type snapshot")).to_be_visible()
    expect(
        unsafe_warning.get_by_role("button", name="Continue with existing settings")
    ).to_have_count(0)
    unsafe_warning.get_by_role("button", name="Choose a replacement").click()
    settings = page.get_by_role("dialog", name="Project Settings")
    expect(settings).to_be_visible()
    settings.locator("#project-mode").click()
    project_type_menu = settings.locator("#project-mode-options")
    expect(project_type_menu).to_be_visible()
    assert project_type_menu.evaluate('node => node.matches(":popover-open")')
    assert project_type_menu.evaluate("node => getComputedStyle(node).position") == "fixed"
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/projects/update") and response.request.method == "POST"
        ),
        timeout=15000,
    ):
        settings.get_by_role("option", name="Mathematics").click()
    settings.get_by_role("button", name="Close Project Settings").click()
    expect(settings).not_to_be_visible()
    replaced = page.request.get(
        f"{FIXTURE_URL}/api/projects/inspect?path={quote(legacy['path'], safe='')}"
    ).json()
    assert replaced["project"]["investigation_type"] == "mathematical"
    assert replaced["project"]["project_type_snapshot"]["id"] == "mathematical"

    # Saving a changed project field persists it and switches back to the pencil.
    project_edit = page.locator(".project-pane-actions").get_by_role(
        "button", name="Edit project fields"
    )
    project_edit.click()
    save_project_fields = page.locator(".project-pane-actions").get_by_role(
        "button", name="Save", exact=True
    )
    expect(save_project_fields).to_be_disabled()
    outcomes = page.get_by_role("textbox", name="Desired Outcomes")
    original_outcomes = outcomes.input_value()
    updated_outcomes = (original_outcomes + "\nBrowser save check.").strip()
    outcomes.fill(updated_outcomes)
    expect(save_project_fields).to_be_enabled()
    save_project_fields.click()
    expect(project_edit).to_be_visible()
    expect(
        page.locator(".project-pane-actions").get_by_role("button", name="Save", exact=True)
    ).to_have_count(0)
    assert (
        page.request.get(
            f"{FIXTURE_URL}/api/projects/inspect?path={quote(legacy['path'], safe='')}"
        ).json()["project"]["desired_outcomes"]
        == updated_outcomes
    )
    # The toolbar must really relinquish edit mode after Save, not merely
    # hide the fields during the update response. A second edit must work.
    expect(project_edit).to_be_enabled()
    project_edit.click()
    toolbar = page.locator(".project-pane-actions")
    expect(toolbar.get_by_role("button", name="Save", exact=True)).to_be_disabled()
    expect(page.get_by_role("textbox", name="Desired Outcomes")).to_have_value(updated_outcomes)
    toolbar.get_by_role("button", name="Cancel", exact=True).click()
    expect(project_edit).to_be_visible()

    # Project Settings contains only project type and difficulty.
    page.get_by_role("button", name="Project settings", exact=True).click()
    project_settings = page.get_by_role("dialog", name="Project Settings")
    # The modal is vertically centered. Wait for async collaboration/model
    # loading before measuring two independent rectangles.
    expect(project_settings.get_by_text("Loading shared settings…", exact=True)).not_to_be_visible()
    expect(project_settings.get_by_role("tab", name="Preferences")).to_have_count(0)
    expect(project_settings.get_by_label("Difficulty")).to_be_visible()
    # The close X uses the shared dialog header's upper-right inset,
    # not the former unusually deep 48px offset.
    close_button = project_settings.get_by_role("button", name="Close Project Settings")
    dialog_box = project_settings.bounding_box()
    close_box = close_button.bounding_box()
    assert dialog_box and close_box
    right_inset = dialog_box["x"] + dialog_box["width"] - (close_box["x"] + close_box["width"] / 2)
    top_inset = close_box["y"] + close_box["height"] / 2 - dialog_box["y"]
    assert 18 <= right_inset <= 35, (dialog_box, close_box)
    assert 18 <= top_inset <= 35, (dialog_box, close_box)
    assert close_box["x"] >= dialog_box["x"]
    assert close_box["x"] + close_box["width"] <= dialog_box["x"] + dialog_box["width"]
    close_button.click()

    # User-wide Settings automatically persists Outcome preferences and
    # Project Types reference switches, without a global Save control.
    page.goto(BASE_URL)
    page.get_by_role("button", name="Settings", exact=True).click()
    settings_dialog = page.get_by_role("dialog", name="User Settings")
    expect(settings_dialog.get_by_role("button", name="Save", exact=True)).to_have_count(0)
    settings_dialog.get_by_role("tab", name="Preferences").click()
    advanced = settings_dialog.get_by_role("checkbox", name="Show advanced Outcome details")
    original_advanced = advanced.is_checked()
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/user-preferences/research-settings")
            and response.request.method == "PUT"
        ),
        timeout=15000,
    ):
        advanced.set_checked(not original_advanced)
    settings_dialog.get_by_role("tab", name="Project Types").click()
    math = settings_dialog.locator(
        '.project-type-card:has(> summary strong:text-is("Mathematics"))'
    )
    math.locator("summary").click()
    with page.expect_response(project_types_put, timeout=15000):
        math.get_by_role("button", name="Disable research reference", exact=False).first.click()
    settings_dialog.get_by_role("button", name="Close Settings").click()
    expect(settings_dialog).not_to_be_visible()
    saved_preferences = page.request.get(f"{FIXTURE_URL}/api/project-types").json()
    assert "mathematical" in saved_preferences["reference_preferences"]

    page.get_by_role("button", name="Settings", exact=True).click()
    restored = page.get_by_role("dialog", name="User Settings")
    restored.get_by_role("tab", name="Preferences").click()
    assert (
        restored.get_by_role("checkbox", name="Show advanced Outcome details").is_checked()
        != original_advanced
    )
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/user-preferences/research-settings")
            and response.request.method == "PUT"
        ),
        timeout=15000,
    ):
        restored.get_by_role("checkbox", name="Show advanced Outcome details").set_checked(
            original_advanced
        )
    restored.get_by_role("button", name="Close Settings").click()

    # Long project titles must align every wrapped line after the independent
    # discipline icon track, not restart subsequent lines beneath that icon.
    long_name = (
        "Why Do Xenopus Tadpoles Temporarily Lose Tail Regeneration? "
        "A Long-Running Investigation of Stage-Dependent Recovery v1 (continued)"
    )
    long_project = project(page, long_name, "mathematical")
    open_project(page, long_project["path"])
    title_row = page.locator(".project-header-title-row")
    title = title_row.locator(".project-header-title")
    expect(title).to_have_text(long_name)
    geometry = title_row.evaluate(
        """row => {
          const title = row.querySelector('.project-header-title');
          const range = document.createRange();
          range.selectNodeContents(title);
          const lines = [...range.getClientRects()].filter(rect => rect.width > 25)
            .map(rect => ({x: rect.x, y: rect.y}));
          const icon = row.querySelector('.research-type-icon').getBoundingClientRect();
          return {lines, iconRight: icon.right};
        }"""
    )
    assert len(geometry["lines"]) >= 2, geometry
    assert all(abs(line["x"] - geometry["lines"][0]["x"]) < 3 for line in geometry["lines"]), (
        geometry
    )
    assert geometry["lines"][0]["x"] > geometry["iconRight"], geometry

    # The same hanging indent applies to the live title button. In particular,
    # the pulsing dot must be vertically centered on the last wrapped line.
    recent_output_at = datetime.now(UTC).isoformat()
    page.route(
        "**/api/projects/papers/progress?*",
        lambda route: route.fulfill(
            json={
                "progress": {
                    "status": "active",
                    "stage": "sections",
                    "current": 1,
                    "total": 3,
                    "started_at": "2026-11-05T01:00:00+00:00",
                    "elapsed_seconds": 90,
                    "last_progress_at": recent_output_at,
                }
            }
        ),
    )
    page.reload()
    active_title = page.locator(".project-header-title-action")
    expect(active_title).to_be_visible(timeout=10000)
    # The project-title hover hint follows its visible text, not the entire header track.
    active_title.hover(position={"x": 12, "y": 12})
    title_tooltip = page.locator("#sigma-ui-tooltip")
    expect(title_tooltip).to_be_visible()
    anchor_box = active_title.bounding_box()
    hint_box = title_tooltip.bounding_box()
    assert anchor_box and hint_box
    assert abs(hint_box["x"] - (anchor_box["x"] + 26)) <= 12, (
        anchor_box,
        hint_box,
    )
    active_geometry = active_title.evaluate(
        """node => {
          const text = node.querySelector('.project-header-title-label');
          const range = document.createRange();
          range.selectNodeContents(text);
          const lines = [...range.getClientRects()].filter(rect => rect.width > 25)
            .map(rect => ({x:rect.x, midY:rect.y + rect.height / 2}));
          const dot = node.querySelector('.research-running-indicator').getBoundingClientRect();
          return {lines, dotMidY: dot.y + dot.height / 2};
        }"""
    )
    assert len(active_geometry["lines"]) >= 2, active_geometry
    assert all(
        abs(line["x"] - active_geometry["lines"][0]["x"]) < 3 for line in active_geometry["lines"]
    ), active_geometry
    assert abs(active_geometry["lines"][-1]["midY"] - active_geometry["dotMidY"]) < 6

    # Paper steps display real completed/total sections and do not duplicate
    # the heartbeat in the Paper N heading. The mocked active project remains
    # provider-free; refreshing tests durable progress exactly as a reconnect.
    step = page.locator(".paper-stage-list [data-paper-step='Write sections']")
    expect(step.locator("strong")).to_have_text("Writing sections (1/3)", timeout=10000)
    expect(step.locator(".paper-activity-line")).to_contain_text("Writing in progress ·")
    # The metadata already reports generating status and elapsed time.
    # Do not repeat a ticking Generating message beneath that line.
    active_draft = page.locator(".papers-pane .paper-draft-card").first
    expect(active_draft.locator(".saved-paper-meta")).to_contain_text("Generating")
    expect(active_draft.locator(".saved-paper-meta")).to_contain_text("Elapsed")
    expect(active_draft.locator(".paper-timeline-message")).to_have_count(0)
    expect(page.locator(".paper-draft-card .paper-draft-pulse")).to_have_count(0)

    def assert_paper_heartbeat(stage, queued=False, reduced=False):
        # Inspect actual CSSAnimation objects, including the ::before effect
        # on the stage. Equal durations alone do not prove equal phase.
        page.wait_for_function(
            """({stage, queued, reduced}) => {
                const card = document.querySelector('.papers-pane .paper-draft-card');
                const title = card?.querySelector('.paper-title-activity');
                const step = card?.querySelector('[data-paper-step="' + stage + '"]');
                if (!title || !step || !step.classList.contains(queued ? 'is-queued' : 'is-active')
                    || !step.getClientRects().length) return false;
                const titleStyle = getComputedStyle(title);
                const stepStyle = getComputedStyle(step, '::before');
                const color = queued ? 'rgb(227, 183, 77)' : 'rgb(85, 189, 112)';
                if (titleStyle.backgroundColor !== color || stepStyle.backgroundColor !== color
                    || titleStyle.borderColor !== stepStyle.borderColor
                    || titleStyle.transform !== stepStyle.transform
                    || titleStyle.boxShadow !== stepStyle.boxShadow) return false;
                const beats = node => node.getAnimations({subtree: true})
                    .filter(a => a.animationName === 'research-running-heartbeat');
                const titleBeats = beats(title);
                const stepBeats = beats(step);
                if (reduced) return titleBeats.length === 0 && stepBeats.length === 0;
                return titleBeats.length === 1 && stepBeats.length === 1
                    && titleBeats[0].startTime === 0 && stepBeats[0].startTime === 0
                    && titleBeats[0].currentTime === stepBeats[0].currentTime;
            }""",
            arg={"stage": stage, "queued": queued, "reduced": reduced},
            timeout=10000,
        )

    def assert_project_heartbeat(queued=False):
        indicator = page.locator(".project-header-title-action .research-running-indicator")
        expect(indicator).to_be_visible(timeout=10000)
        expect(indicator).to_have_css(
            "background-color",
            "rgb(227, 183, 77)" if queued else "rgb(85, 189, 112)",
            timeout=15000,
        )
        expect(indicator).to_have_css(
            "border-color",
            "rgb(234, 193, 106)" if queued else "rgb(112, 200, 137)",
            timeout=15000,
        )

    assert_paper_heartbeat("Write sections")
    assert_project_heartbeat()
    active_disclosure = active_draft.locator(".saved-paper-title-toggle")
    active_disclosure.click()
    expect(active_draft.locator(".paper-stage-list")).to_be_hidden()
    active_disclosure.click()
    expect(active_draft.locator(".paper-stage-list")).to_be_visible()
    assert_paper_heartbeat("Write sections")
    page.emulate_media(reduced_motion="reduce")
    assert_paper_heartbeat("Write sections", reduced=True)
    page.emulate_media(reduced_motion="no-preference")
    assert_paper_heartbeat("Write sections")
    # A live Planning paper must not advertise a restart at any future
    # step. The same actual UI handles a stopped/failed run whose last
    # streamed stage is stale; its durable resume stage takes precedence.
    page.unroute("**/api/projects/papers/progress?*")
    progress_case = {
        "status": "active",
        "stage": "planning",
        "current": None,
        "total": None,
        "started_at": "2026-11-05T01:00:00+00:00",
        "elapsed_seconds": 90,
    }
    reached_case = {"stage": "planning"}
    checkpoint_stages = ["started", "review", "evidence", "planning"]
    checkpoint_reads = []

    def planning_progress(route):
        route.fulfill(json={"progress": progress_case})

    def planning_checkpoints(route):
        checkpoint_reads.append(route.request.url)
        route.fulfill(
            json={
                "snapshot_sha256": "a" * 64,
                "stages": checkpoint_stages,
                "resume_stage": "planning",
                "reached_stage": reached_case["stage"],
            }
        )

    page.route("**/api/projects/papers/progress?*", planning_progress)
    page.route("**/api/projects/papers/unfinished-checkpoints?*", planning_checkpoints)

    progress_case.update(
        stage="editorial_revision",
        current=1,
        total=3,
        detail="Editing paragraphs",
    )
    page.reload()
    revise_step = page.locator(
        ".papers-pane .paper-draft-card [data-paper-step='Editorial Revision']"
    )
    expect(revise_step.locator("strong")).to_have_text("Revising (1/3)", timeout=10000)
    expect(revise_step.locator(".paper-activity-line")).to_have_text("Editing paragraphs")
    for completed_batches in (2, 3):
        progress_case["current"] = completed_batches
        expect(revise_step.locator("strong")).to_have_text(
            f"Revising ({completed_batches}/3)", timeout=10000
        )
    progress_case.update(current=3, total=4, detail="Reviewing edits")
    expect(revise_step.locator("strong")).to_have_text("Revising (3/4)", timeout=10000)
    expect(revise_step.locator(".paper-activity-line")).to_have_text("Reviewing edits")
    progress_case.update(stage="planning", current=None, total=None)
    progress_case.pop("detail")

    def assert_unreached_paper_steps():
        card = page.locator(".papers-pane .paper-draft-card").first
        timeline = card.locator(".paper-stage-list")
        # Wait for the requested progress to hydrate before inspecting the
        # disclosure. The initial render can be collapsed before active
        # progress automatically opens the card.
        expected_status = {
            "active": "Generating",
            "interrupted": "Interrupted",
            "cancelled": "Stopped",
            "failed": "Failed",
        }[progress_case["status"]]
        expect(card.locator(".saved-paper-meta")).to_contain_text(expected_status, timeout=10000)
        expect(timeline.locator("[data-paper-step='Planning'] strong")).to_have_text("Planning")
        disclosure = card.locator(".saved-paper-title-toggle")
        if disclosure.get_attribute("aria-expanded") == "false":
            disclosure.click()
        expect(timeline).to_be_visible(timeout=10000)
        for label in ("Write sections", "Validate", "Proofread", "Generate PDF", "Score", "Finish"):
            future = timeline.locator(f"[data-paper-step='{label}']")
            expect(future).to_be_visible()
            if progress_case["status"] == "active" and label in {"Proofread", "Score"}:
                action = future.get_by_role("button", name=f"Skip {label}", exact=True)
                expect(action).to_have_attribute("data-tooltip", "Skip")
                expect(future.get_by_role("button")).to_have_count(1)
                continue
            expect(future.locator("button, [tabindex], [data-tooltip]")).to_have_count(0)
            assert future.get_attribute("data-tooltip") is None
            assert (
                future.locator("strong").evaluate("node => getComputedStyle(node).cursor")
                == "default"
            )
        before = len(checkpoint_reads)
        future = timeline.locator("[data-paper-step='Write sections']")
        future.hover()
        future.click()
        expect(page.get_by_role("dialog", name="Confirm unfinished paper restart")).to_have_count(0)
        # Stopped runs can independently prefetch capabilities; only the
        # active case has no concurrent checkpoint lookup.
        if progress_case["status"] == "active":
            assert len(checkpoint_reads) == before
        return timeline

    # Reconnect while queued; then let the real progress poll replace Starting
    # with Planning in the same card without a reload.
    progress_case.update(status="queued", stage="queued")
    page.reload()
    queued_card = page.locator(".papers-pane .paper-draft-card").first
    expect(queued_card.locator(".saved-paper-meta")).to_contain_text("Queued", timeout=10000)
    queued_disclosure = queued_card.locator(".saved-paper-title-toggle")
    if queued_disclosure.get_attribute("aria-expanded") == "false":
        queued_disclosure.click()
    assert_paper_heartbeat("Starting", queued=True)
    assert_project_heartbeat(queued=True)

    # Mixed project activity: a running session wins over the queued paper.
    # The live activity poll drives the real project header; the actual
    # queued Paper card remains yellow throughout the change.
    activity_case = {
        "runs": [
            {"kind": "paper", "status": "queued", "id": "fixture-paper", "number": 1},
            {"kind": "session", "status": "active", "id": "fixture-session", "number": 1},
        ]
    }

    def project_activity(route):
        route.fulfill(json=activity_case)

    page.route("**/api/projects/activity-runs?*", project_activity)
    assert_project_heartbeat()
    assert_paper_heartbeat("Starting", queued=True)
    activity_case["runs"].pop()
    assert_project_heartbeat(queued=True)
    activity_case["runs"].clear()
    page.unroute("**/api/projects/activity-runs?*", project_activity)

    page.emulate_media(reduced_motion="reduce")
    assert_paper_heartbeat("Starting", queued=True, reduced=True)
    page.emulate_media(reduced_motion="no-preference")
    assert_paper_heartbeat("Starting", queued=True)
    progress_case.update(status="active", stage="planning")
    timeline = assert_unreached_paper_steps()
    skip_requests = []

    def skip_stage(route):
        body = route.request.post_data_json
        skip_requests.append((body["stage"], body["skip"]))
        status = {"proofreading": "pending"} if body["skip"] else {}
        progress_case["optional_stages"] = status
        route.fulfill(json={"optional_stages": status})

    page.route("**/api/projects/papers/skip-stage", skip_stage)
    proofread = timeline.locator("[data-paper-step='Proofread']")
    proofread.get_by_role("button", name="Skip Proofread", exact=True).click()
    undo = proofread.get_by_role("button", name="Don't skip Proofread", exact=True)
    expect(undo).to_have_attribute("data-tooltip", "Don't skip")
    expect(proofread.get_by_text("Will skip", exact=True)).to_be_visible()
    undo.click()
    expect(proofread.get_by_role("button", name="Skip Proofread", exact=True)).to_be_visible()
    assert skip_requests == [("proofreading", True), ("proofreading", False)]
    page.unroute("**/api/projects/papers/skip-stage", skip_stage)
    assert_paper_heartbeat("Planning")
    assert_project_heartbeat()
    expect(timeline.locator("[data-paper-step='Starting'].is-past")).to_be_visible()
    planning = timeline.get_by_role("button", name="Restart paper at step Planning")
    expect(planning).to_be_visible()
    planning.focus()
    planning.press("Enter")
    planning_restart = page.get_by_role("dialog", name="Confirm unfinished paper restart")
    expect(planning_restart.get_by_role("button", name="Confirm", exact=True)).to_be_enabled(
        timeout=10000
    )
    planning_restart.get_by_role("button", name="Cancel").click()
    expect(planning_restart).to_have_count(0)

    # The API may have advanced or rewound since the last visible poll.
    # Reject a stale Planning click if the fresh checkpoint lookup says
    # the new attempt is still extracting evidence. Never Stop or reset it.
    reached_case["stage"] = "evidence"
    planning.click()
    expect(planning_restart).to_contain_text("has not reached the selected step")
    expect(planning_restart.get_by_role("button", name="Confirm", exact=True)).to_be_disabled()
    planning_restart.get_by_role("button", name="Cancel").click()
    reached_case["stage"] = "planning"

    for stopped_status in ("interrupted", "cancelled", "failed"):
        progress_case.update(
            status=stopped_status,
            stage="validation",
            resume_stage="planning",
        )
        page.reload()
        timeline = assert_unreached_paper_steps()
        expect(
            page.locator(".project-header-title-action .research-running-indicator")
        ).to_have_count(0)
        expect(page.locator(".project-header-title-idle-action")).to_be_visible()
        expect(
            timeline.get_by_role("button", name="Restart paper at step Planning")
        ).to_be_visible()

    # A skipped editorial stage remains restartable. Its durable restart
    # boundary is Writing, since the revision pass consumes that manuscript.
    progress_case.update(
        status="failed",
        stage="editorial_revision",
        resume_stage="validation",
        editorial_stage_version=1,
        optional_stages={"editorial_revision": "skipped"},
    )
    reached_case["stage"] = "validation"
    checkpoint_stages.append("writing")
    page.reload()
    revise_card = page.locator(".papers-pane .paper-draft-card").first
    revise_timeline = revise_card.locator(".paper-stage-list")
    revise_button = revise_timeline.get_by_role(
        "button", name="Restart paper at step Editorial Revision", exact=True
    )
    expect(revise_button).to_be_visible(timeout=10000)
    expect(revise_button).to_be_enabled()
    expect(revise_button).to_have_attribute(
        "data-tooltip", "Restart paper at step Editorial Revision"
    )
    revise_button.click()
    revise_restart = page.get_by_role("dialog", name="Confirm unfinished paper restart")
    expect(revise_restart).to_contain_text("Restart paper at Write sections?")
    revise_restart.get_by_role("button", name="Cancel").click()
    expect(revise_restart).to_have_count(0)

    page.unroute("**/api/projects/papers/unfinished-checkpoints?*", planning_checkpoints)
    page.unroute("**/api/projects/papers/progress?*", planning_progress)
    stale_output_at = (datetime.now(UTC) - timedelta(minutes=6)).isoformat()
    page.route(
        "**/api/projects/papers/progress?*",
        lambda route: route.fulfill(
            json={
                "progress": {
                    "status": "active",
                    "stage": "sections",
                    "current": 2,
                    "total": 3,
                    "sections_total": 3,
                    "started_at": "2026-11-05T01:00:00+00:00",
                    "elapsed_seconds": 91,
                    "last_progress_at": stale_output_at,
                }
            }
        ),
    )
    page.reload()
    step = page.locator(".paper-stage-list [data-paper-step='Write sections']")
    expect(step.locator("strong")).to_have_text("Writing sections (2/3)", timeout=10000)
    expect(step.locator(".paper-activity-line")).to_contain_text("No recent writing activity for")
    page.unroute("**/api/projects/papers/progress?*")
    page.route(
        "**/api/projects/papers/progress?*",
        lambda route: route.fulfill(
            json={
                "progress": {
                    "status": "active",
                    "stage": "validation",
                    "current": None,
                    "total": None,
                    "sections_total": 3,
                    "started_at": "2026-11-05T01:00:00+00:00",
                    "elapsed_seconds": 92,
                }
            }
        ),
    )
    page.reload()
    step = page.locator(".paper-stage-list [data-paper-step='Write sections']")
    expect(step.locator("strong")).to_have_text("Wrote sections (3)", timeout=10000)
    expect(step.locator(".paper-activity-line")).to_have_count(0)
    assert_paper_heartbeat("Validate")

    # The Papers list has individual session-style cards, not one shared
    # border with internal separators. The grid gap applies equally to all
    # drafts and saved versions.
    cards_style = page.locator(".papers-pane .saved-paper-library").evaluate(
        """library => {
          const card = library.querySelector(':scope > .saved-paper-card');
          const outer = getComputedStyle(library);
          const inner = getComputedStyle(card);
          return {
            display: outer.display,
            gap: Number.parseFloat(outer.rowGap),
            outerBorder: outer.borderTopWidth,
            cardBorder: inner.borderTopWidth,
            cardRadius: Number.parseFloat(inner.borderTopLeftRadius),
            cardBackground: inner.backgroundColor
          };
        }"""
    )
    assert cards_style["display"] == "grid", cards_style
    assert cards_style["gap"] >= 8, cards_style
    assert cards_style["outerBorder"] == "0px", cards_style
    assert cards_style["cardBorder"] == "1px", cards_style
    assert cards_style["cardRadius"] >= 5, cards_style
    assert cards_style["cardBackground"] != "rgba(0, 0, 0, 0)", cards_style

    # Stop -> Play: a compatible checkpoint must offer BOTH Resume and
    # provider-free Start over. No tooltip should claim a generation conflict
    # while Play is enabled. All paper endpoints below are local fixtures.
    paper_fixture = {
        "checkpoint": True,
        "stopped": True,
        "reset_ready": False,
        "resume": True,
        "pdf": True,
        "scored": False,
    }
    saved_paper = {
        "paper_id": "fixture-paper-1",
        "paper_version": 1,
        "download_basename": "fixture-paper",
        "title": "Saved fixture paper",
        "created_at": "2026-11-05T01:00:00+00:00",
        "snapshot_sha256": "a" * 64,
        "pdf_sha256": "c" * 64,
        "validation_warnings": [],
        "pdf_available": True,
        "generation": {
            "mode": "api_key",
            "model": "fixture-model",
            "reasoning_effort": "high",
            "call_limit": 1,
            "publication_status": "proofreading_complete",
            "editorial_stage_version": 1,
            "optional_stages": {"editorial_revision": "skipped"},
        },
    }
    page.route(
        "**/api/projects/proposals/config?*",
        lambda route: route.fulfill(
            json={
                "available": True,
                "binding": "fixture:account",
                "mode": "api_key",
                "model": "fixture-model",
                "reasoning_effort": "high",
            }
        ),
    )
    page.route(
        "**/api/projects/papers/preflight?*",
        lambda route: route.fulfill(
            json={
                "checkpoint_exists": paper_fixture["checkpoint"],
                "checkpoint_can_restart": paper_fixture["checkpoint"],
                "restart_ready": paper_fixture["reset_ready"],
                "resume_available": paper_fixture["checkpoint"] and paper_fixture["resume"],
                "incomplete_one_shot": paper_fixture["checkpoint"] and not paper_fixture["resume"],
                "snapshot_sha256": "a" * 64,
                "outline_complete": False,
                "draft_recovery_available": False,
                "completed_sections": 0,
            }
        ),
    )
    page.unroute("**/api/projects/papers/progress?*")

    def stopped_progress(route):
        route.fulfill(
            json={
                "progress": (
                    {
                        "status": "cancelled",
                        "stage": "sections",
                        "current": 1,
                        "total": 3,
                        "started_at": "2026-11-05T01:00:00+00:00",
                        "elapsed_seconds": 93,
                    }
                    if paper_fixture["stopped"]
                    else None
                )
            }
        )

    page.route("**/api/projects/papers/progress?*", stopped_progress)

    def paper_list(route):
        paper = {**saved_paper, "pdf_available": paper_fixture["pdf"]}
        if paper_fixture["scored"]:
            paper["score"] = {
                "total": 82,
                "rubric_id": "fixture",
                "rubric_version": 3,
                "pdf_sha256": "c" * 64,
                "provisional": True,
                "categories": {
                    key: {
                        "earned": 82,
                        "max": 100,
                        "weight": 1 / 6,
                        "explanation": "Fixture-only category score.",
                    }
                    for key in (
                        "tex_correctness",
                        "readability",
                        "sustained_answer",
                        "research_rigor",
                        "evidence",
                        "visuals",
                    )
                },
            }
        route.fulfill(json={"papers": [paper], "paper_count": 1})

    page.route("**/api/projects/papers?*", paper_list)
    page.route(
        "**/api/projects/papers/fixture-paper-1?*",
        lambda route: route.fulfill(
            json={
                **saved_paper,
                "pdf_sha256": "c" * 64,
                "draft": {
                    "title": "Saved fixture paper",
                    "abstract": "Test document",
                    "abstract_claim_ids": [],
                    "problem_framing": [],
                    "problem_framing_claim_ids": [],
                    "methods": [],
                    "methods_claim_ids": [],
                    "claims": [],
                    "sections": [],
                    "limitations": [],
                    "open_obligations": [],
                    "conclusions": [],
                    "conclusion_claim_ids": [],
                },
                "snapshot": {"sources": []},
            }
        ),
    )
    page.reload()
    play = page.get_by_role("button", name="Resume paper", exact=True)
    expect(play).to_be_enabled(timeout=10000)
    # Metadata is always visible; the progress bar and all details share one
    # disclosure boundary for unfinished AND published papers.
    draft = page.locator(".paper-draft-card").first
    draft_steps = draft.locator(".paper-unified-timeline .paper-stage-list")
    expect(draft.locator(".paper-unified-timeline .saved-paper-meta")).to_be_visible()
    draft_disclosure = draft.locator(".saved-paper-title-toggle")
    if draft_disclosure.get_attribute("aria-expanded") == "true":
        draft_disclosure.click()
    expect(draft_steps).to_be_hidden()
    draft_disclosure.click()
    expect(draft_steps).to_be_visible()
    published = page.locator('[data-paper-id="fixture-paper-1"]')
    published_steps = published.locator(".paper-unified-timeline .paper-stage-list")
    published_disclosure = published.locator(".saved-paper-title-toggle")
    if published_disclosure.get_attribute("aria-expanded") == "true":
        published_disclosure.click()
    expect(published.locator(".paper-unified-timeline .saved-paper-meta")).to_be_visible()
    expect(published_steps).to_be_hidden()
    published_disclosure.click()
    expect(published_steps).to_be_visible()
    assert play.locator("xpath=..").get_attribute("data-tooltip") == "Resume paper generation"
    restart = page.get_by_role("button", name="Start over on paper generation")
    expect(restart).to_be_enabled()

    # Saved-paper score actions follow the metadata rather than floating
    # right, and do not inherit the busy/generation disable state.
    meta = page.locator('[data-paper-id="fixture-paper-1"] .saved-paper-meta')
    score = meta.get_by_role("button", name="Score", exact=True)
    expect(score).to_be_enabled()
    # The score is now an underlined inline action, not a separate
    # trailing "See score" control.
    score_position = meta.evaluate(
        """node => {
          const text = node.querySelector('p');
          const button = node.querySelector('button');
          const style = getComputedStyle(button);
          return {inline: button.parentElement === node || button.parentElement === text,
            underlined: style.textDecorationLine.includes('underline'),
            label: button.textContent.trim()};
        }"""
    )
    assert score_position["inline"] is True, score_position
    assert score_position["underlined"] is True, score_position
    assert score_position["label"] == "Score", score_position

    # Verify a real Play dispatch (locally intercepted, never sent to AI).
    dispatched: list[str] = []
    dispatch_payloads: list[dict] = []

    def simulate_generation(route):
        dispatched.append(route.request.method)
        dispatch_payloads.append(route.request.post_data_json)
        route.fulfill(status=409, json={"error": "Fixture paper dispatch intercepted"})

    page.route("**/api/projects/papers", simulate_generation)
    play.click()
    expect(page.get_by_role("button", name="Resume paper", exact=True)).to_be_enabled(timeout=10000)
    assert dispatched == ["POST"], dispatched
    assert play.locator("xpath=..").get_attribute("data-tooltip") == "Resume paper generation"

    # Restart clears the checkpoint and automatically dispatches Play.
    reset_calls: list[str] = []

    def simulate_restart(route):
        reset_calls.append(route.request.method)
        payload = route.request.post_data_json
        assert payload["long_form"] is False, payload
        paper_fixture["checkpoint"] = False
        paper_fixture["stopped"] = False
        paper_fixture["reset_ready"] = True
        route.fulfill(json={"snapshot_sha256": "a" * 64})

    page.route("**/api/projects/papers/restart", simulate_restart)
    restart.click()
    confirm_restart = page.get_by_role("dialog", name="Confirm start over on paper generation")
    expect(confirm_restart).to_be_visible()
    # Start over uses an anchored popup, not a card inserted into the Paper.
    bounds = confirm_restart.bounding_box()
    assert bounds is not None
    viewport = page.viewport_size
    assert viewport is not None
    assert 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= viewport["width"]
    assert 0 <= bounds["y"] and bounds["y"] + bounds["height"] <= viewport["height"]
    assert reset_calls == [], reset_calls
    confirm_restart.get_by_role("button", name="Cancel").click()
    expect(confirm_restart).to_have_count(0)
    assert reset_calls == [], reset_calls
    restart.click()
    page.keyboard.press("Escape")
    expect(confirm_restart).to_have_count(0)
    assert reset_calls == [], reset_calls
    restart.click()
    expect(confirm_restart).to_be_visible()
    # The timeline remains visible when details are collapsed; dismiss the
    # popup from a guaranteed outside point, not the collapsed details.
    meta.click(position={"x": 5, "y": 5})
    expect(confirm_restart).to_have_count(0)
    assert reset_calls == [], reset_calls
    restart.click()
    # Hold the reset response to prove that Confirm dismisses and Restarting
    # renders BEFORE the server responds, not merely after a fast fixture.
    page.evaluate("""() => {
      const originalFetch = window.fetch.bind(window);
      window.fetch = (...args) => {
        if (args[0] !== '/api/projects/papers/restart') return originalFetch(...args);
        return new Promise((resolve, reject) => {
          window.__releasePaperRestart = () => {
            window.fetch = originalFetch;
            originalFetch(...args).then(resolve, reject);
          };
        });
      };
    }""")
    confirm_restart.get_by_role("button", name="Confirm").click()
    expect(confirm_restart).to_have_count(0, timeout=1500)
    expect(
        page.locator(".papers-pane .paper-draft-card").first.locator(".paper-timeline-message")
    ).to_contain_text("Restarting...", timeout=1500)
    assert reset_calls == [], reset_calls
    page.evaluate("window.__releasePaperRestart()")
    for _ in range(80):
        if len(dispatched) >= 2:
            break
        page.wait_for_timeout(100)
    assert reset_calls == ["POST"], reset_calls
    assert dispatched == ["POST"] * 2, dispatched
    expect(page.get_by_role("button", name="Generate paper")).to_be_enabled(timeout=10000)
    expect(page.get_by_role("button", name="Start over on paper generation")).to_have_count(0)
    # A real reload must not resurrect Start over from the reset receipt.
    page.reload()
    expect(page.get_by_role("button", name="Generate paper")).to_be_enabled(timeout=10000)
    expect(page.get_by_role("button", name="Start over on paper generation")).to_have_count(0)
    # Play and subsequent Stop can create new discardable work.
    page.get_by_role("button", name="Generate paper").click()
    # The frontend refreshes preflight before dispatch; wait for the
    # intercepted request rather than racing React's async handler.
    for _ in range(50):
        if len(dispatched) == 3:
            break
        page.wait_for_timeout(100)
    assert dispatched == ["POST"] * 3, dispatched
    expect(page.get_by_role("button", name="Generate paper")).to_be_enabled(timeout=10000)
    paper_fixture["reset_ready"] = False
    paper_fixture["checkpoint"] = True
    paper_fixture["stopped"] = True
    page.reload()
    expect(page.get_by_role("button", name="Start over on paper generation")).to_be_enabled(
        timeout=10000
    )
    paper_fixture["checkpoint"] = False

    # Queue cancellation may leave only a stopped receipt (no saved checkpoint).
    # Confirming restart clears the receipt and dispatches a fresh attempt.
    paper_fixture["stopped"] = True
    page.reload()
    start_over = page.get_by_role("button", name="Start over on paper generation")
    expect(start_over).to_be_enabled(timeout=10000)
    discard_calls: list[str] = []

    def simulate_discard(route):
        discard_calls.append(route.request.method)
        paper_fixture["stopped"] = False
        route.fulfill(json={"discarded": True})

    page.route("**/api/projects/papers/discard", simulate_discard)
    start_over.click()
    queued_confirm = page.get_by_role("dialog", name="Confirm start over on paper generation")
    expect(queued_confirm).to_be_visible()
    assert discard_calls == [], discard_calls
    queued_confirm.get_by_role("button", name="Confirm").click()
    for _ in range(80):
        if len(dispatched) >= 4:
            break
        page.wait_for_timeout(100)
    assert discard_calls == ["POST"], discard_calls
    assert dispatched == ["POST"] * 4, dispatched
    expect(page.get_by_role("button", name="Generate paper")).to_be_enabled(timeout=10000)

    # A stopped paid one-shot call with no saved draft cannot resume. Play
    # remains enabled but requires confirmation before restarting and making
    # another potentially billable provider request. Start over is unchanged.
    paper_fixture["checkpoint"] = True
    paper_fixture["resume"] = False
    paper_fixture["stopped"] = True
    paper_fixture["reset_ready"] = False
    page.reload()
    fresh_play = page.get_by_role("button", name="Generate paper")
    expect(fresh_play).to_be_enabled(timeout=10000)
    expect(page.get_by_role("button", name="Start over on paper generation")).to_be_enabled()
    expect(fresh_play.locator("xpath=..")).to_have_attribute(
        "data-tooltip", "Start a new paper attempt (confirmation required)", timeout=10000
    )
    fresh_play.click()
    play_confirm = page.get_by_role("group", name="Confirm new paper generation attempt")
    expect(play_confirm).to_be_visible()
    assert reset_calls == ["POST"], reset_calls
    assert dispatched == ["POST"] * 4, dispatched
    play_confirm.get_by_role("button", name="Cancel").click()
    expect(play_confirm).to_have_count(0)
    fresh_play.click()
    page.keyboard.press("Escape")
    expect(play_confirm).to_have_count(0)
    assert reset_calls == ["POST"], reset_calls
    # Switching to Start over dismisses Play's popup without changing the
    # original Start over confirmation or causing provider requests.
    fresh_play.click()
    expect(play_confirm).to_be_visible()
    page.get_by_role("button", name="Start over on paper generation").click()
    expect(play_confirm).to_have_count(0)
    original_confirm = page.get_by_role("dialog", name="Confirm start over on paper generation")
    expect(original_confirm).to_be_visible()
    original_confirm.get_by_role("button", name="Cancel").click()
    assert reset_calls == ["POST"], reset_calls
    fresh_play.click()
    actions = play_confirm.locator(".session-remove-confirm-actions button")
    assert actions.count() == 2
    first_box, second_box = actions.nth(0).bounding_box(), actions.nth(1).bounding_box()
    assert first_box and second_box and abs(first_box["y"] - second_box["y"]) < 3
    assert (
        actions.nth(0).evaluate("(button) => getComputedStyle(button).textDecorationLine")
        == "underline"
    )
    assert (
        actions.nth(1).evaluate("(button) => getComputedStyle(button).textDecorationLine")
        == "underline"
    )
    # This Play confirmation is also a restart. Hold checkpoint reset so the
    # immediate acknowledgment cannot be mistaken for a fast server response.
    page.evaluate("""() => {
      const originalFetch = window.fetch.bind(window);
      window.fetch = (...args) => {
        if (args[0] !== '/api/projects/papers/restart') return originalFetch(...args);
        return new Promise((resolve, reject) => {
          window.__releasePlayRestart = () => {
            window.fetch = originalFetch;
            originalFetch(...args).then(resolve, reject);
          };
        });
      };
    }""")
    play_confirm.get_by_role("button", name="Confirm", exact=True).click()
    expect(play_confirm).to_have_count(0, timeout=1500)
    expect(
        page.locator(".papers-pane .paper-draft-card").first.locator(".paper-timeline-message")
    ).to_contain_text("Restarting...", timeout=1500)
    assert reset_calls == ["POST"], reset_calls
    page.evaluate("window.__releasePlayRestart()")
    for _ in range(80):
        if len(dispatched) == 5:
            break
        page.wait_for_timeout(100)
    assert reset_calls == ["POST", "POST"], reset_calls
    assert dispatched == ["POST"] * 5, dispatched
    expect(page.get_by_role("button", name="Generate paper")).to_be_enabled(timeout=10000)
    expect(page.get_by_role("button", name="Start over on paper generation")).to_have_count(0)

    # Score stays clickable even when the PDF is unavailable; the user gets
    # an actionable explanation instead of an inert control.
    paper_fixture["pdf"] = False
    page.reload()
    score = page.locator('[data-paper-id="fixture-paper-1"] .saved-paper-meta').get_by_role(
        "button", name="Score", exact=True
    )
    expect(score).to_be_enabled()
    score.click()
    expect(
        page.locator(".papers-pane")
        .get_by_role("alert")
        .filter(has_text="A PDF is required before this paper can be scored.")
    ).to_be_visible()

    paper_fixture["pdf"] = True
    paper_fixture["scored"] = True
    page.reload()
    scored = page.locator('[data-paper-id="fixture-paper-1"] .saved-paper-meta')
    score_link = scored.locator("button.paper-inline-score")
    expect(score_link).to_be_enabled()
    assert score_link.inner_text().startswith("Score "), score_link.inner_text()
    paper_row = page.locator('[data-paper-id="fixture-paper-1"]')
    # A paper title link spans the row. Anchor hovertext next to the text
    # under the pointer, not near the middle of this full-width link.
    paper_title_link = paper_row.locator(".paper-title-open-link")
    paper_title_link.hover(position={"x": 8, "y": 8})
    paper_hint = page.locator("#sigma-ui-tooltip")
    expect(paper_hint).to_be_visible()
    link_box = paper_title_link.bounding_box()
    tip_box = paper_hint.bounding_box()
    assert link_box and tip_box
    assert abs(tip_box["x"] - (link_box["x"] + 22)) <= 12, (link_box, tip_box)
    star_box = paper_row.locator(".paper-title-star").bounding_box()
    paper_title_box = paper_row.locator(".saved-paper-second-line").bounding_box()
    assert star_box and paper_title_box
    assert abs(star_box["x"] - paper_title_box["x"]) <= 2, (star_box, paper_title_box)
    scored_inline = scored.evaluate(
        """node => {
          const button = node.querySelector('button');
          return (button.parentElement === node ||
            button.parentElement === node.querySelector('p')) &&
            getComputedStyle(button).textDecorationLine.includes('underline');
        }"""
    )
    assert scored_inline, "Score N/100 must be an underlined inline See score action"

    score_link.click()
    score_dialog = page.get_by_role("dialog", name="Paper Score")
    expect(score_dialog).not_to_contain_text(
        "This saved score is reused unless you explicitly choose to rescore."
    )
    expect(score_dialog.get_by_role("button", name="Rescore paper")).to_have_count(0)
    expect(score_dialog.get_by_role("button", name="Confirm rescore")).to_have_count(0)
    score_dialog.get_by_role("button", name="Close paper score").click()

    # The outer Paper chevron controls both the progress bar and summary.
    # Every step preceding Finished is interactive, with a verified rewind
    # boundary chosen at or before the clicked display step.
    rewind_calls: list[dict] = []

    def rewind_fixture(route):
        if route.request.method == "GET":
            route.fulfill(
                json={
                    "paper_id": "fixture-paper-1",
                    "paper_version": 1,
                    "source_pdf_sha256": "c" * 64,
                    "snapshot_sha256": "a" * 64,
                    "include_diagrams": True,
                    "stages": [
                        {
                            "id": "started",
                            "label": "Started",
                            "description": "Restart from original frozen evidence.",
                        },
                        {
                            "id": "typesetting",
                            "label": "Validated manuscript",
                            "description": "Reuse validated manuscript.",
                        },
                        {
                            "id": "writing",
                            "label": "Writing",
                            "description": "Rewrite from the frozen evidence.",
                        },
                        {
                            "id": "editorial_revision",
                            "label": "Editorial Revision",
                            "description": "Retry revision from the archived manuscript.",
                        },
                    ],
                }
            )
        else:
            body = route.request.post_data_json
            rewind_calls.append(body)
            route.fulfill(
                json={
                    "created": True,
                    "source_paper_id": "fixture-paper-1",
                    "snapshot_sha256": "a" * 64,
                    "stage": body["stage"],
                    "run_id": body["run_id"],
                    "number": 2,
                }
            )

    page.route("**/api/projects/papers/fixture-paper-1/rewind**", rewind_fixture)
    heading = paper_row.locator(".saved-paper-title-toggle")
    previous = heading.get_attribute("aria-expanded")
    heading.click()
    changed = heading.get_attribute("aria-expanded")
    assert previous != changed, "Ordinary click must toggle the Paper"
    expect(paper_row.locator(".paper-unified-timeline .paper-stage-list")).to_be_visible()
    expect(paper_row.locator(".ai-paper-preview")).to_be_visible()
    assert paper_row.locator(".paper-stage-list li.is-past").count() == 10
    heading.click(modifiers=["Shift"])
    assert heading.get_attribute("aria-expanded") != changed
    expect(paper_row.locator(".paper-unified-timeline .paper-stage-list")).to_be_hidden()
    assert page.get_by_role("dialog", name="Restart from checkpoint · Paper 1").count() == 0
    heading.click()
    expect(paper_row.locator(".paper-unified-timeline .paper-stage-list")).to_be_visible()
    start_button = paper_row.get_by_role("button", name="Restart paper at step Started")
    expect(start_button).to_be_visible()
    score_step = paper_row.get_by_role("button", name="View paper score")
    expect(score_step).to_be_visible()
    score_step.click()
    expect(page.get_by_role("dialog", name="Paper Score")).to_be_visible()
    page.get_by_role("dialog", name="Paper Score").get_by_role(
        "button", name="Close paper score"
    ).click()
    for step in (
        "Review publication standards",
        "Extract evidence",
        "Planning",
        "Write sections",
        "Editorial Revision",
        "Validate",
        "Proofread",
        "Generate PDF",
    ):
        expect(
            paper_row.get_by_role("button", name=f"Restart paper at step {step}")
        ).to_be_visible()
    assert paper_row.get_by_role("button", name="Restart paper at step Finish").count() == 0
    revise_restart_button = paper_row.get_by_role(
        "button", name="Restart paper at step Editorial Revision"
    )
    skipped_revision = paper_row.locator(
        ".paper-stage-list li[data-paper-step='Editorial Revision']"
    )
    expect(skipped_revision).to_have_class("is-skipped")
    assert skipped_revision.evaluate("node => getComputedStyle(node, '::before').content") == '"✗"'
    assert (
        skipped_revision.evaluate("node => getComputedStyle(node, '::before').color")
        == "rgb(239, 168, 154)"
    )
    assert skipped_revision.evaluate(
        """step => {
            const marker = getComputedStyle(step, '::before');
            const label = getComputedStyle(step.querySelector('.paper-step-restart'));
            const outcome = getComputedStyle(step.querySelector('.paper-step-outcome'));
            return [marker, label, outcome].map(style => [style.gridColumn, style.gridRow]);
        }"""
    ) == [["1", "1"], ["2", "1"], ["2", "2"]]
    assert (
        skipped_revision.locator("strong").evaluate("node => getComputedStyle(node).color")
        == "rgb(220, 231, 240)"
    )
    expect(revise_restart_button).to_have_attribute(
        "data-tooltip", "Restart paper at step Editorial Revision"
    )
    revise_restart_button.click()
    revise_restart_dialog = page.get_by_role("dialog", name="Confirm paper restart")
    expect(revise_restart_dialog).to_contain_text("Restart paper 1 at Editorial Revision?")
    revise_restart_dialog.get_by_role("button", name="Cancel").click()
    expect(revise_restart_dialog).to_have_count(0)
    # The old shaded buttons are now transparent with underline only on hover.
    hover_style = start_button.evaluate("""button => {
      const base = getComputedStyle(button);
      const background = base.backgroundColor;
      button.dispatchEvent(new MouseEvent('mousemove', {bubbles: true}));
      return {background, decoration: base.textDecorationLine};
    }""")
    assert hover_style["background"] in ("rgba(0, 0, 0, 0)", "transparent"), hover_style
    start_button.click()
    start_group = page.get_by_role("dialog", name="Confirm paper restart")
    expect(start_group).to_contain_text("Restart paper from beginning?")
    assert "checkpoint" not in start_group.inner_text().lower()
    assert start_group.locator("p").first.inner_text().strip().endswith("?")
    start_group.get_by_role("button", name="Cancel").click()
    # Clicking non-checkpoint Extract evidence rewinds to Started on a saved
    # Paper (the fixture offers Started, Writing, and Proofread boundaries).
    paper_row.get_by_role("button", name="Restart paper at step Extract evidence").click()
    evidence_group = page.get_by_role("dialog", name="Confirm paper restart")
    expect(evidence_group).to_contain_text("Restart paper from beginning?")
    evidence_group.get_by_role("button", name="Cancel").click()
    paper_row.get_by_role("button", name="Restart paper at step Write sections").click()
    restart_group = page.get_by_role("dialog", name="Confirm paper restart")
    expect(restart_group).to_be_visible()
    assert restart_group.locator("p").first.inner_text().strip() == (
        "Restart paper 1 at Write sections?"
    )
    assert rewind_calls == []
    restart_group.get_by_role("button", name="Cancel").click()
    expect(restart_group).to_have_count(0)
    assert rewind_calls == []
    paper_row.get_by_role("button", name="Restart paper at step Write sections").click()
    restart_group = page.get_by_role("dialog", name="Confirm paper restart")
    confirm = restart_group.get_by_role("button", name="Confirm", exact=True)
    expect(confirm).to_be_enabled(timeout=10000)
    # A published paper starts a separate draft. Hold its checkpoint admission
    # to verify the confirmation closes and the new run appears optimistically.
    page.evaluate("""() => {
      const originalFetch = window.fetch.bind(window);
      window.fetch = (...args) => {
        if (!String(args[0]).includes('/api/projects/papers/fixture-paper-1/rewind') ||
            args[1]?.method !== 'POST') return originalFetch(...args);
        return new Promise((resolve, reject) => {
          window.__releasePaperRewind = () => {
            window.fetch = originalFetch;
            originalFetch(...args).then(resolve, reject);
          };
        });
      };
    }""")
    confirm.click()
    expect(restart_group).to_have_count(0, timeout=1500)
    expect(
        page.locator(".papers-pane .paper-draft-card").first.locator(".paper-timeline-message")
    ).to_contain_text("Restarting...", timeout=1500)
    assert rewind_calls == [], rewind_calls
    page.evaluate("window.__releasePaperRewind()")
    for _ in range(60):
        if rewind_calls:
            break
        page.wait_for_timeout(50)
    assert len(rewind_calls) == 1, rewind_calls
    assert rewind_calls[0]["stage"] == "writing"
    assert rewind_calls[0]["source_pdf_sha256"] == "c" * 64
    assert rewind_calls[0]["expected_snapshot_sha256"] == "a" * 64
    assert rewind_calls[0]["confirm_restart"] is True
    assert rewind_calls[0]["run_id"]
    expect(paper_row).to_be_visible()
    page.unroute("**/api/projects/papers/fixture-paper-1/rewind**")

    # A fresh-start preflight error has no durable paper run to supply its
    # failure_reason. A successful reconciliation must not erase the error.
    paper_fixture.update(checkpoint=False, stopped=False, reset_ready=False)
    with page.expect_response(
        lambda response: "/api/projects/papers/preflight?" in response.url and response.ok
    ):
        page.reload()
    new_paper = page.get_by_role("button", name="New paper", exact=True)
    expect(new_paper).to_be_enabled(timeout=10000)
    start_error = (
        "Section 2 could not be written because the saved evidence identity cannot be verified. "
        "The preceding sections and all completed research remain intact. Before resuming, "
        "review the selected evidence, verify the original source and resolve any missing "
        "material. After these checks, resume the saved paper and review your provider usage "
        "before making another request. Keep this recovery guidance visible in full."
    )
    assert len(start_error) > 250
    before_dispatch = len(dispatched)
    new_paper.click()
    page.route(
        "**/api/projects/papers/preflight?*",
        lambda route: route.fulfill(status=400, json={"error": start_error}),
        times=1,
    )
    with page.expect_response(
        lambda response: "/api/projects/papers/preflight?" in response.url and response.ok
    ):
        page.get_by_role("button", name="Start Paper", exact=True).click()
        expect(
            page.locator('.paper-draft-card [data-paper-step="Editorial Revision"]')
        ).to_be_visible()
    notice = page.get_by_role("alert", name="Paper generation feedback")
    expect(notice.locator("p").first).to_have_text(start_error)
    expect(new_paper).to_be_enabled()

    def assert_notice_geometry():
        geometry = notice.evaluate(
            """node => {
              const rect = node.getBoundingClientRect();
              const parent = node.parentElement;
              const style = getComputedStyle(node);
              return {
                width: rect.width, parentWidth: parent.clientWidth,
                right: rect.right, viewport: window.innerWidth,
                scrollWidth: node.scrollWidth, clientWidth: node.clientWidth,
                scrollHeight: node.scrollHeight, clientHeight: node.clientHeight,
                wrap: style.overflowWrap
              };
            }"""
        )
        assert geometry["width"] >= 0.9 * geometry["parentWidth"], geometry
        assert geometry["width"] <= geometry["viewport"] + 1, geometry
        assert geometry["scrollWidth"] <= geometry["clientWidth"] + 1, geometry
        assert geometry["scrollHeight"] <= geometry["clientHeight"] + 1, geometry
        assert geometry["wrap"] == "anywhere", geometry
        expect(notice.get_by_role("button", name="Dismiss paper generation notice")).to_be_visible()

    page.set_viewport_size({"width": 1440, "height": 900})
    assert_notice_geometry()
    page.set_viewport_size({"width": 390, "height": 844})
    expect(notice.locator("p").first).to_have_text(start_error)
    assert_notice_geometry()
    page.set_viewport_size({"width": 1440, "height": 900})
    # The refresh also performs a successful preflight for the unchanged
    # project. The failure must remain visible and explicitly dismissible.
    expect(notice).to_be_visible()
    assert len(dispatched) == before_dispatch, dispatched
    notice.get_by_role("button", name="Dismiss paper generation notice").click()
    expect(notice).to_have_count(0)

    # A new attempt can pass preflight and reach the existing POST fixture.
    new_paper.click()
    settings_paper.click()
    paper_options.get_by_role("checkbox", name="Automatically score paper").uncheck()
    paper_close.click()
    page.get_by_role("button", name="Start Paper", exact=True).click()
    expect(notice).to_contain_text("Fixture paper dispatch intercepted")
    assert len(dispatched) == before_dispatch + 1, dispatched
    assert dispatch_payloads[-1]["automatically_score_paper"] is False
    assert dispatch_payloads[-1]["editorial_attention"] == "local"
    expect(notice).not_to_contain_text(start_error)
    notice.get_by_role("button", name="Dismiss paper generation notice").click()

    # A published PDF moves from active scoring to its saved card on Skip.
    # The idle collaboration poll must leave an older restart receipt alone.
    score_progress = {
        "status": "active",
        "stage": "scoring",
        "current": None,
        "total": None,
        "started_at": saved_paper["created_at"],
        "elapsed_seconds": 93,
        "editorial_stage_version": 1,
        "detail": "Waiting for scoring provider response",
    }
    scoring_run = {
        "run_id": "b" * 32,
        "number": 1,
        "status": "active",
        "paper_id": saved_paper["paper_id"],
        "can_control": True,
        "preflight_needed": False,
        "progress": score_progress,
    }
    older_run = {
        "run_id": "d" * 32,
        "number": 2,
        "status": "interrupted",
        "can_control": True,
        "can_resume": True,
        "preflight_needed": False,
        "progress": {
            **score_progress,
            "status": "interrupted",
            "stage": "queued",
            "detail": "Restart checkpoint prepared · ready to resume",
        },
    }
    score_skips = []

    def score_progress_fixture(route):
        runs = [scoring_run, older_run] if score_skips else [scoring_run]
        route.fulfill(json={"progress": score_progress, "runs": runs})

    def finish_without_score(route):
        score_skips.append(route.request.post_data_json)
        stages = {"editorial_revision": "failed", "scoring": "skipped"}
        saved_paper["editorial_skip_diagnostic"] = (
            "Independent editorial assessment rejected local edits."
        )
        saved_paper["generation"]["optional_stages"] = stages
        scoring_run["status"] = "complete"
        score_progress.update(status="complete", stage="complete", optional_stages=stages)
        route.fulfill(json={"optional_stages": {"scoring": "pending"}})

    page.route("**/api/projects/papers/progress?*", score_progress_fixture)
    page.route("**/api/projects/papers/skip-stage", finish_without_score)
    page.route(
        "**/api/projects/collaboration?*",
        lambda route: route.fulfill(
            json={
                "owner": "fixture@example.com",
                "you": "fixture@example.com",
                "collaborators": [],
                "revision": 0,
                "shared": True,
            }
        ),
    )
    paper_fixture["scored"] = False
    page.reload()
    active_score = page.locator(".paper-draft-card").get_by_role("button", name="Skip Score")
    expect(active_score).to_be_visible()
    before_skip = len(api_requests)
    active_score.click()
    final_card = page.locator('[data-paper-id="fixture-paper-1"]')
    expect(final_card.locator('[data-paper-step="Finish"]')).to_have_text("Finished")
    expect(final_card.locator('[data-paper-step="Score"]')).to_contain_text("Skipped.")
    expect(final_card.locator('[data-paper-step="Editorial Revision"]')).to_contain_text(
        "Did not complete."
    )
    expect(final_card).to_contain_text(
        "Editorial Revision did not complete: Independent editorial assessment rejected local edits."
    )
    skipped_score = final_card.locator('[data-paper-step="Score"]')
    assert skipped_score.evaluate(
        """step => {
            const marker = getComputedStyle(step, '::before');
            const label = getComputedStyle(step.querySelector('.paper-step-restart, strong'));
            return [marker.content, marker.color, marker.gridRow, label.gridRow];
        }"""
    ) == ['"✗"', "rgb(239, 168, 154)", "1", "1"]
    older_card = page.locator(f'[data-paper-run="{older_run["run_id"]}"]')
    expect(older_card).to_be_visible()
    with page.expect_response(
        lambda response: (
            "/api/projects/papers/progress?" in response.url and "run_id=" not in response.url
        )
    ):
        pass
    expect(older_card.get_by_role("button", name="Expand steps for Paper 2")).to_be_visible()
    expect(final_card.locator('[data-paper-step="Finish"]')).to_be_visible()
    assert len(score_skips) == 1
    assert score_skips[0]["run_id"] == scoring_run["run_id"]
    assert score_skips[0]["stage"] == "scoring" and score_skips[0]["skip"] is True
    assert not [
        url
        for url, body in api_requests[before_skip:]
        if body is not None and any(action in url for action in ("/restart", "/rewind", "/cancel"))
    ]

    assert not errors, errors
    browser.close()

print(
    "PASS Project Types autosave, references, deleted-type recovery, papers, "
    "responsive Settings, and no global Save button."
)
