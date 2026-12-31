"""Mock-only provider header and Gemini lifecycle acceptance for #1335."""

import os
import re
from urllib.parse import urlparse
from uuid import uuid4

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect, sync_playwright

BASE_URL = os.environ.get("SIGMA_BROWSER_BASE_URL", "http://127.0.0.1:5173").rstrip("/")
FIXTURE_URL = os.environ.get("SIGMA_BROWSER_FIXTURE_URL", "http://127.0.0.1:8001").rstrip("/")


def forward_api(route):
    headers = dict(route.request.headers)
    headers["origin"] = os.environ.get("SIGMA_BROWSER_REQUEST_ORIGIN", BASE_URL)
    route.fulfill(
        response=route.fetch(url=route.request.url.replace(BASE_URL, FIXTURE_URL), headers=headers)
    )


personal = {
    "connection_id": "personal-fixture",
    "provider": "chatgpt",
    "availability": "available",
}
sponsored = {
    "connection_id": "sponsored-fixture",
    "provider": "chatgpt_sponsored",
    "availability": "available",
}
state = {
    "revision": 1,
    "selected": personal["connection_id"],
    "mode": "auto",
    "connections": [personal, sponsored],
    "scenario": "single",
    "attempt": 0,
    "inventory_failure": False,
    "preference_conflict": False,
    "catalog_failure_after_commit": False,
    "catalog_failure": False,
    "capability": True,
    "session_generation": "fixture-session-a",
    "selection_uncertain": False,
    "explicit_selection": False,
    "personal_staging_available": False,
    "api_key_configuration_available": False,
    "model_selection_enabled": True,
    "signed_out": False,
    "secondary": None,
    "mode_fixture": False,
    "mode_reject": False,
    "mode_bad_readback": False,
    "mode_readback_pending": False,
    "mode_revoked": False,
    "gemini_resume_busy": False,
    "gemini_projects_busy": False,
}
calls = []
preferences = {}
mode_preferences = {}
pro_preferences = {}
catalog_revisions = {}
late_starts = []
late_confirms = []
receipts = {}


def inventory():
    return {
        "provider_ui_version": 1,
        "revision": str(state["revision"]),
        "mode": state["mode"],
        "requested_connection_id": state["selected"]
        if state["mode"] in ("explicit", "browse")
        else None,
        "effective_connection_id": state["selected"] if state["model_selection_enabled"] else None,
        "connections": state["connections"],
        **(
            {
                "explicit_selection": True,
                "personal_staging_available": state["personal_staging_available"],
                "api_key_configuration_available": state["api_key_configuration_available"],
                "model_selection_enabled": state["model_selection_enabled"],
            }
            if state["explicit_selection"]
            else {}
        ),
        **(
            {
                "secondary": {
                    "configured": True,
                    "requested_connection_id": state["secondary"],
                    "effective_connection_id": state.get("secondary_effective", state["secondary"]),
                    "unavailable_reason": None,
                }
            }
            if state["explicit_selection"] and state.get("secondary")
            else {}
        ),
    }


def model_catalog(connection_id):
    if state["mode_fixture"] and connection_id == sponsored["connection_id"]:
        # Synthetic reviewed capabilities, not a claim about live entitlement.
        modes = [{"id": "standard", "label": "Standard"}, {"id": "pro", "label": "Pro"}]
        if state["mode_revoked"]:
            modes = modes[:1]
        efforts = [{"id": "high", "label": "High"}, {"id": "medium", "label": "Medium"}]
        models = [
            {
                "id": "top",
                "label": "Top",
                "relative_cost": "$$",
                "availability": "available",
                "efforts": efforts,
                "modes": modes,
            },
            {
                "id": "middle",
                "label": "Middle",
                "relative_cost": "$",
                "availability": "available",
                "efforts": efforts,
                "modes": modes[:1],
            },
            {
                "id": "low",
                "label": "Low",
                "relative_cost": "$",
                "availability": "available",
                "efforts": efforts,
                "modes": modes,
            },
        ]
    elif connection_id == personal["connection_id"]:
        models = [
            {
                "id": "personal-model",
                "label": "Personal model",
                "availability": "available",
                "efforts": [{"id": "high", "label": "High"}],
            }
        ]
    else:
        efforts = [
            {"id": "dynamic-a", "label": "Dynamic A"},
            {"id": "dynamic-b", "label": "Dynamic B"},
        ]
        # Deliberately returned out of cost order; the Model dropdown must
        # sort by reviewed relative cost rather than backend catalog order.
        models = [
            {
                "id": "fixture-gemini-b",
                "label": "Fixture Gemini B",
                "availability": "available",
                "relative_cost": "$$",
                "efforts": efforts,
            },
            {
                "id": "fixture-gemini-a",
                "label": "Fixture Gemini A",
                "availability": "available",
                "relative_cost": "$",
                "efforts": efforts,
            },
            {
                "id": "fixture-throttled",
                "label": "Temporarily throttled",
                "availability": "temporarily_throttled",
                "efforts": efforts,
            },
        ]
    selected = preferences.get(
        connection_id,
        (
            "personal-model" if connection_id == personal["connection_id"] else "fixture-gemini-a",
            models[0]["efforts"][0]["id"],
        ),
    )
    prefer_pro = pro_preferences.get(connection_id)
    selected_model = next((m for m in models if m["id"] == selected[0]), {})
    effective_mode = (
        "pro"
        if prefer_pro and any(m["id"] == "pro" for m in selected_model.get("modes", []))
        else "standard"
    )
    return {
        "connection_id": connection_id,
        "revision": str(catalog_revisions.get(connection_id, 0)),
        "models": models,
        "selected_model_id": selected[0],
        "selected_thinking_id": selected[1],
        **(
            {"prefer_pro": prefer_pro, "selected_mode_id": effective_mode}
            if prefer_pro is not None
            else {"selected_mode_id": mode_preferences.get(connection_id, "standard")}
            if state["mode_fixture"] and connection_id == sponsored["connection_id"]
            else {}
        ),
    }


def provider_api(route):
    path = urlparse(route.request.url).path.removeprefix("/api/ai/")
    body = route.request.post_data_json if route.request.method != "GET" else None
    calls.append((path, body))
    if "/operations/" in path:
        operation_id = path.rsplit("/", 1)[1]
        result = receipts.get(operation_id, {"operation_id": operation_id, "status": "unknown"})
        route.fulfill(json=result)
        return
    if path == "providers":
        if state["inventory_failure"]:
            route.fulfill(status=503, json={"detail": "fixture unavailable"})
            return
        result = inventory()
    elif path in ("providers/model-test/preview", "providers/model-test/check"):
        route.fulfill(status=404, json={"detail": "Model test preview unavailable."})
        return
    elif path == "providers/select":
        operation_id = body["operation_id"]
        assert operation_id not in receipts
        if body["expected_revision"] != str(state["revision"]):
            rejected = {
                "operation_id": operation_id,
                "status": "rejected",
                "error_code": "stale_revision",
                "revision": str(state["revision"]),
            }
            receipts[operation_id] = rejected
            route.fulfill(status=409, json=rejected)
            return
        if state["selection_uncertain"]:
            receipts[operation_id] = {"operation_id": operation_id, "status": "pending"}
            route.fulfill(status=503, json={"detail": "fixture outcome unknown"})
            return
        receipts[operation_id] = {"operation_id": operation_id, "status": "applied"}
        if body.get("model_selection_enabled") is False:
            assert state["explicit_selection"] and body["connection_id"] is None
            state.update(mode="browse", model_selection_enabled=False)
        elif body["connection_id"] is None:
            assert not state["explicit_selection"]
            state.update(selected=personal["connection_id"], mode="auto")
        else:
            assert body["connection_id"] in {c["connection_id"] for c in state["connections"]}
            state.update(
                selected=body["connection_id"], mode="explicit", model_selection_enabled=True
            )
        state["revision"] += 1
        result = inventory()
    elif path == "providers/swap":
        operation_id = body["operation_id"]
        assert operation_id not in receipts
        assert body["expected_revision"] == str(state["revision"])
        assert body["primary_connection_id"] == state["selected"]
        assert body["secondary_connection_id"] == state["secondary"]
        assert body["primary_preference_revision"] == str(
            catalog_revisions.get(state["selected"], 0)
        )
        assert body["secondary_preference_revision"] == str(
            catalog_revisions.get(state["secondary"], 0)
        )
        state["selected"], state["secondary"] = state["secondary"], state["selected"]
        state["revision"] += 1
        receipts[operation_id] = {"operation_id": operation_id, "status": "applied"}
        result = inventory()
    elif path.startswith("providers/"):
        _, connection_id, action = path.split("/")
        if action == "preferences":
            operation_id = body["operation_id"]
            assert operation_id not in receipts
            assert body["expected_revision"] == str(catalog_revisions.get(connection_id, 0))
            if state["mode_fixture"] and connection_id == sponsored["connection_id"]:
                if state["mode_reject"]:
                    # A real competing owner revision wins before this write.
                    state["mode_reject"] = False
                    state["revision"] += 1
                if body["expected_selection_revision"] != str(state["revision"]):
                    receipts[operation_id] = {"operation_id": operation_id, "status": "rejected"}
                    route.fulfill(status=409, json={"detail": "fixture stale mode CAS"})
                    return
                assert connection_id == (
                    state["secondary"] if body.get("slot") == "secondary" else state["selected"]
                )
                catalog = model_catalog(connection_id)
                chosen = next(m for m in catalog["models"] if m["id"] == body["model_id"])
                assert body["thinking_id"] in {e["id"] for e in chosen["efforts"]}
                if "prefer_pro" in body:
                    assert type(body["prefer_pro"]) is bool and "mode_id" not in body
                    pro_preferences[connection_id] = body["prefer_pro"]
                else:
                    mode = body.get("mode_id")
                    assert mode in {m["id"] for m in chosen["modes"]}
                    mode_preferences[connection_id] = mode
                if state["mode_bad_readback"]:
                    state["mode_bad_readback"] = False
                    state["mode_readback_pending"] = True
            if connection_id == personal["connection_id"] and "prefer_pro" in body:
                assert type(body["prefer_pro"]) is bool and "mode_id" not in body
                assert body["expected_selection_revision"] == str(state["revision"])
                pro_preferences[connection_id] = body["prefer_pro"]
            if state["preference_conflict"]:
                state["preference_conflict"] = False
                # A concurrent preference update advances the revision; this
                # operation is durably rejected, not a lost applied response.
                preferences[connection_id] = (body["model_id"], body["thinking_id"])
                catalog_revisions[connection_id] = catalog_revisions.get(connection_id, 0) + 1
                receipts[operation_id] = {"operation_id": operation_id, "status": "rejected"}
                route.fulfill(status=409, json={"detail": "fixture CAS conflict"})
                return
            receipts[operation_id] = {"operation_id": operation_id, "status": "applied"}
            preferences[connection_id] = (body["model_id"], body["thinking_id"])
            catalog_revisions[connection_id] = catalog_revisions.get(connection_id, 0) + 1
            # The real backend also advances owner revision on fenced saves;
            # otherwise the role pill would keep an obsolete Standard catalog.
            if state["mode_fixture"] and body.get("expected_selection_revision") is not None:
                state["revision"] += 1
            if state["catalog_failure_after_commit"]:
                state["catalog_failure_after_commit"] = False
                state["catalog_failure"] = True
        else:
            assert action == "models"
            if state["catalog_failure"]:
                route.fulfill(status=503, json={"detail": "fixture catalog unavailable"})
                return
        result = model_catalog(connection_id)
        if (
            action == "models"
            and state["mode_readback_pending"]
            and connection_id == sponsored["connection_id"]
        ):
            state["mode_readback_pending"] = False
            result["selected_mode_id"] = "standard"
            if "prefer_pro" in result:
                result["prefer_pro"] = not result["prefer_pro"]
    elif path == "gemini/start":
        assert body == {}
        assert route.request.headers["content-type"].startswith("application/json")
        state["attempt"] += 1
        if state["gemini_resume_busy"]:
            state["gemini_resume_busy"] = False
            route.fulfill(status=409, json={"detail": {"code": "busy"}})
            return
        result = {
            "attempt_id": f"attempt-{state['attempt']}",
            "authorization_url": "https://accounts.google.com/o/oauth2/v2/auth?fixture=1",
        }
        if state["scenario"] == "late_start":
            late_starts.append((route, result))
            return
    elif path == "gemini/status":
        assert body["attempt_id"] == f"attempt-{state['attempt']}"
        result = {
            "status": "authorizing" if state["scenario"] == "waiting" else "project_selection",
            "pending_id": f"pending-{state['attempt']}",
            "account_label": "fixture-b@example.invalid"
            if state["scenario"] == "multiple"
            else "fixture-a@example.invalid",
        }
    elif path == "gemini/resume":
        assert body == {}
        result = {
            "pending_id": f"pending-{state['attempt']}",
            "account_label": "fixture-b@example.invalid",
        }
    elif path == "gemini/projects":
        assert body["pending_id"] == f"pending-{state['attempt']}"
        if state["gemini_projects_busy"]:
            state["gemini_projects_busy"] = False
            route.fulfill(status=409, json={"detail": {"code": "busy"}})
            return
        projects = [{"project_id": "sample-project-a", "display_name": "Sample A"}]
        if state["scenario"] == "multiple":
            projects.append({"project_id": "sample-project-b", "display_name": "Sample B"})
        elif state["scenario"] == "manual":
            projects = []
        result = {
            "projects": projects,
            "discovery_status": "unavailable" if state["scenario"] == "manual" else "complete",
            "manual_allowed": True,
            "confirmation_required": True,
        }
    elif path == "gemini/cancel":
        assert body in (
            {"attempt_id": f"attempt-{state['attempt']}"},
            {"pending_id": f"pending-{state['attempt']}"},
        )
        if state.get("gemini_cancel_fail_once"):
            state["gemini_cancel_fail_once"] = False
            route.fulfill(status=503, json={"detail": "fixture cancellation unavailable"})
            return
        result = {"cancelled": True, "remote_revoked": False}
    elif path == "personal/stage/start":
        state["attempt"] += 1
        attempt = f"personal-attempt-{state['attempt']}"
        result = {
            "attempt_id": attempt,
            "authorization_url": f"/api/ai/personal/stage/open/{attempt}",
        }
    elif path == "personal/stage/status":
        assert body["attempt_id"] == f"personal-attempt-{state['attempt']}"
        if state.get("personal_waiting"):
            result = {"status": "authorizing"}
        elif state.get("personal_policy_denied"):
            result = {
                "status": "declined",
                "diagnostic_code": "organization_policy_denied",
                "message": "synthetic-provider-text-not-for-display",
            }
        else:
            result = {
                "status": "account_selection",
                "pending_id": f"personal-pending-{state['attempt']}",
                "account_label": "staged-chatgpt@example.invalid",
            }
    elif path == "personal/stage/cancel":
        if state.get("personal_policy_denied"):
            assert body == {"attempt_id": f"personal-attempt-{state['attempt']}"}
        else:
            assert body == {"pending_id": f"personal-pending-{state['attempt']}"}
        result = {"cancelled": True}
    elif path == "personal/stage/commit-selection":
        assert body["pending_id"] == f"personal-pending-{state['attempt']}"
        assert body["expected_revision"] == str(state["revision"])
        operation_id = body["operation_id"]
        assert operation_id not in receipts
        connection = {
            **personal,
            "account_label": "staged-chatgpt@example.invalid",
        }
        state["connections"] = [
            connection if c["provider"] == "chatgpt" else c for c in state["connections"]
        ]
        state.update(
            selected=connection["connection_id"], mode="explicit", model_selection_enabled=True
        )
        state["revision"] += 1
        result = {
            "operation_id": operation_id,
            "status": "applied",
            "connection_id": connection["connection_id"],
            "revision": str(state["revision"]),
        }
        receipts[operation_id] = result
    elif path == "gemini/verify":
        assert state["explicit_selection"]
        assert body["pending_id"] == f"pending-{state['attempt']}"
        assert body["location"] == "global"
        if body["project_id"] == "denied-project":
            route.fulfill(status=403, json={"detail": {"code": "project_denied"}})
            return
        result = {
            "project_id": body["project_id"],
            "location": body["location"],
            "validation": {
                "iam": "verified",
                "vertex_api": "enabled",
                "billing": "enabled",
                "inference": "unverified",
            },
        }
    elif path == "gemini/catalog":
        result = {
            "project_id": body["project_id"],
            "location": "global",
            "models": [
                model
                for model in model_catalog("gemini-fixture")["models"]
                if model["availability"] == "available"
            ],
        }
    elif path == "gemini/commit-selection":
        assert state["explicit_selection"]
        operation_id = body["operation_id"]
        assert operation_id not in receipts
        assert body["expected_revision"] == str(state["revision"])
        assert body["pending_id"] == f"pending-{state['attempt']}"
        assert body["location"] == "global"
        assert body["project_id"] != "denied-project"
        models = model_catalog("gemini-fixture")["models"]
        assert any(
            m["id"] == body["model_id"]
            and m["availability"] == "available"
            and body["thinking_id"] in {e["id"] for e in m["efforts"]}
            for m in models
        )
        preferences["gemini-fixture"] = (body["model_id"], body["thinking_id"])
        connection = {
            "connection_id": "gemini-fixture",
            "provider": "gemini",
            "account_label": "fixture-a@example.invalid",
            "project_id": body["project_id"],
            "availability": "available",
        }
        state["connections"] = [personal, sponsored, connection]
        state.update(
            selected=connection["connection_id"], mode="explicit", model_selection_enabled=True
        )
        state["revision"] += 1
        result = {
            "operation_id": operation_id,
            "status": "applied",
            "connection_id": connection["connection_id"],
            "revision": str(state["revision"]),
        }
        receipts[operation_id] = result
    elif path == "gemini/confirm":
        operation_id = body["operation_id"]
        assert operation_id not in receipts
        assert body["pending_id"] == f"pending-{state['attempt']}"
        assert body["location"] == "global"
        connection = {
            "connection_id": "gemini-fixture",
            "provider": "gemini",
            "account_label": "fixture-a@example.invalid",
            "project_id": body["project_id"],
            "availability": "available",
        }
        result = {
            **connection,
            "location": "global",
            "status": "connected",
            "validation": {"iam": "verified"},
        }
        if state["scenario"] == "late_confirm":
            late_confirms.append((route, result))
            return
        receipts[operation_id] = {
            "operation_id": operation_id,
            "status": "applied",
            "connection_id": connection["connection_id"],
        }
        state["connections"] = [personal, sponsored, connection]
        state["revision"] += 1
    elif path == "gemini/disconnect":
        operation_id = body["operation_id"]
        assert operation_id not in receipts
        assert body["connection_id"] == "gemini-fixture"
        receipts[operation_id] = {"operation_id": operation_id, "status": "applied"}
        state["connections"] = [personal, sponsored]
        state.update(selected=personal["connection_id"], mode="auto")
        state["revision"] += 1
        result = {"disconnected": True, "remote_revoked": False}
    else:
        raise AssertionError(path)
    route.fulfill(json=result)


def count(path):
    return sum(name == path for name, _ in calls)


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(
        executable_path=os.environ.get(
            "SIGMA_BROWSER_EXECUTABLE",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        ),
        headless=True,
    )
    context = browser.new_context(viewport={"width": 1280, "height": 850})
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    # No external provider navigation or inference traffic.
    page.add_init_script("window.open = () => null;")
    page.route("https://accounts.google.com/**", lambda route: route.abort())
    page.route("**/api/**", forward_api)

    def cloud_status(route):
        response = route.fetch(url=route.request.url.replace(BASE_URL, FIXTURE_URL))
        result = response.json()
        # The old v1 fixture intentionally covers compatibility separately.
        result["provider_connector_available"] = state["explicit_selection"]
        result["provider_registration_ready"] = state["explicit_selection"]
        if state["capability"]:
            result["provider_ui_version"] = 2 if state["explicit_selection"] else 1
        if state.get("hosted"):
            result["target"] = "hosted"
        if state["signed_out"]:
            result.update(enabled=True, ready=True, authenticated=False, user=None, account=None)
            result.pop("provider_session_generation", None)
        else:
            result["provider_session_generation"] = state["session_generation"]
        route.fulfill(response=response, json=result)

    # Exercise actual ordinary local status BEFORE installing the synthetic
    # registered inventory/auth marker. No Gemini administrator settings.
    page.goto(BASE_URL)
    status = page.request.get(FIXTURE_URL + "/api/cloud-auth/status").json()
    assert status["provider_connector_available"] is True, status
    assert status["provider_registration_ready"] is False, status
    assert status.get("provider_connector_setup_missing"), status
    assert not status.get("provider_ui_version"), status
    startup_pill = page.get_by_role("combobox", name="Model provider", exact=True)
    expect(startup_pill).to_be_visible()
    expect(startup_pill).to_be_visible()
    startup_pill.click()
    startup_dialog = page.get_by_role("dialog", name="Model provider")
    expect(startup_dialog).to_be_visible()
    # The actual startup fixture uses an API key, not a Personal plan.
    # Do not misrepresent it as verified ChatGPT authorization.
    expect(startup_dialog.get_by_text("Not connected", exact=True)).to_be_visible()
    expect(
        startup_dialog.get_by_text(re.compile("administrator setup|GEMINI_|GOOGLE_"))
    ).to_have_count(0)
    expect(startup_dialog.get_by_role("button", name="Use selected provider")).to_have_count(0)
    startup_provider = startup_dialog.get_by_role("combobox", name="Provider")
    expect(startup_dialog.get_by_role("checkbox", name="Enable model selection")).to_have_count(0)
    expect(startup_provider).to_have_attribute("data-value", "chatgpt")
    geometry = startup_dialog.evaluate(
        """d => {
          const provider = [...d.querySelectorAll('.model-provider-inline')].find(
            row => row.firstElementChild?.textContent === 'Provider');
          if (!provider) throw new Error('Provider row missing');
          const children = [...provider.children].map(x => x.getBoundingClientRect());
          const p = d.querySelector('.sigma-select-compact').getBoundingClientRect();
          return {centers: children.map(r => r.top + r.height / 2),
                  dropdown: p.width, dialog: d.clientWidth};
        }"""
    )
    assert len(geometry["centers"]) == 3, geometry
    assert max(geometry["centers"]) - min(geometry["centers"]) < 5, geometry
    assert geometry["dropdown"] < geometry["dialog"] * 0.8, geometry
    bounds = startup_dialog.bounding_box()
    # Approved fixed-height centered dialog; the provider row contains
    # the label, compact selector and account action.
    assert bounds and abs(bounds["height"] - 680) < 5, bounds
    assert abs(bounds["width"] - 702) < 5, bounds
    # html reserves a stable scrollbar gutter. Chromium's clientWidth
    # can still include it, while fixed-position elements exclude it.
    # Measure the independent fixed overlay area, including its origin.
    overlay = page.evaluate(
        """() => {
          const probe = document.createElement('div');
          probe.style.cssText = 'position:fixed;inset:0;visibility:hidden;pointer-events:none';
          document.body.append(probe);
          try { return probe.getBoundingClientRect().toJSON(); }
          finally { probe.remove(); }
        }"""
    )
    assert abs(bounds["y"] + bounds["height"] / 2 - (overlay["y"] + overlay["height"] / 2)) < 5, (
        bounds,
        overlay,
    )
    assert abs(bounds["x"] + bounds["width"] / 2 - (overlay["x"] + overlay["width"] / 2)) < 5, (
        bounds,
        overlay,
    )
    startup_dialog.screenshot(path="/tmp/provider-ui-local-disconnected.png")
    # Real no-auth local backend, not an intercepted master response.
    # The isolated fixture has a synthetic API key; no upstream calls.
    master_url = FIXTURE_URL + "/api/ai/local-selection"
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/ai/local-selection") and response.request.method == "POST"
        )
    ) as disabled:
        startup_provider.click()
        page.get_by_role("option", name="None", exact=True).click()
    assert disabled.value.ok, disabled.value.text()
    expect(startup_provider).to_have_attribute("data-value", "none")
    expect(startup_provider).to_be_enabled()
    saved = page.request.get(master_url).json()
    assert saved["enabled"] is False
    blocked = page.request.post(
        FIXTURE_URL + "/api/chat/turn", data={}, headers={"Origin": BASE_URL}
    )
    assert blocked.status == 409, blocked.text()
    startup_dialog.get_by_role("button", name="Close model provider").click()
    expect(startup_dialog).to_have_count(0)
    assert page.request.get(master_url).json() == saved
    expect(startup_pill).to_have_text("No model provider")
    startup_pill.click()
    expect(startup_provider).to_have_attribute("data-value", "none")
    # Restore the isolated fixture's real verified API-key setting for the
    # subsequent synthetic Personal OAuth scenario; never invoke a model.
    restored = page.request.post(
        master_url,
        data={"enabled": True, "expected_revision": saved["revision"]},
        headers={"Origin": BASE_URL},
    )
    assert restored.ok, restored.text()
    startup_dialog.get_by_role("button", name="Close model provider").click()
    page.reload()
    expect(startup_pill).to_be_visible()
    startup_pill.click()
    expect(startup_provider).to_have_attribute("data-value", "chatgpt")
    startup_provider.click()
    page.get_by_role("option", name="Gemini", exact=True).click()
    expect(
        startup_dialog.get_by_text(re.compile("Gemini requires administrator setup"))
    ).to_be_visible()
    expect(startup_provider).to_have_attribute("data-value", "gemini")
    expect(startup_dialog.get_by_role("button", name="Connect", exact=True)).to_be_disabled()
    startup_provider.click()
    page.get_by_role("option", name="ChatGPT", exact=True).click()
    expect(startup_provider).to_have_attribute("data-value", "chatgpt")
    expect(startup_dialog.get_by_role("button", name="Connect", exact=True)).to_be_enabled()
    expect(startup_dialog.get_by_text("Not connected", exact=True)).to_be_visible()
    expect(
        startup_dialog.get_by_text(re.compile("administrator setup|GEMINI_|GOOGLE_"))
    ).to_have_count(0)
    expect(startup_provider).to_be_enabled()
    # An unverified draft does not pause or switch the existing payer.
    assert page.request.get(master_url).json() == restored.json()
    expect(page.get_by_role("dialog", name=re.compile("Connect to ChatGPT"))).to_have_count(0)
    # Only explicit None pauses access. Exercise the real endpoint before
    # the subsequent stale-admission and verified-account scenarios.
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/ai/local-selection") and response.request.method == "POST"
        )
    ) as paused_response:
        startup_provider.click()
        page.get_by_role("option", name="None", exact=True).click()
    assert paused_response.value.ok, paused_response.value.text()
    expect(startup_provider).to_have_attribute("data-value", "none")
    expect(startup_provider).to_be_enabled()
    assert page.request.get(master_url).json()["enabled"] is False
    startup_dialog.get_by_role("button", name="Close model provider").click()
    expect(startup_dialog).to_have_count(0)

    # Keep the real no-Gemini status route. Substitute only offline Personal
    # authorization/health responses; never contact OAuth or a model provider.
    personal_state = {"connected": False}
    personal_calls = []

    def legacy_connection(route):
        connected = personal_state["connected"]
        route.fulfill(
            json={
                "mode": "chatgpt",
                "status": "connected" if connected else "disconnected",
                "label": "Connected to ChatGPT" if connected else "Connect to ChatGPT",
                "guidance": "",
                "checked_at": None,
                "ttl_seconds": 60,
                "accounts": [],
                **(
                    {
                        "active_account": "fixture-personal",
                        "account_label": "fixture@example.invalid",
                    }
                    if connected
                    else {}
                ),
            }
        )

    def legacy_auth(route):
        path = urlparse(route.request.url).path
        personal_calls.append(path)
        if path.endswith("/begin"):
            route.fulfill(
                json={
                    "id": "fixture-personal-attempt",
                    "authorization_url": "/api/ai/auth/open/fixture-personal-attempt",
                }
            )
        elif "/attempt/" in path:
            personal_state["connected"] = True
            route.fulfill(json={"status": "connected"})
        else:
            route.fulfill(status=200, json={})

    connection_route = re.compile(r"/api/ai/connection(?:\?.*)?$")
    page.route(connection_route, legacy_connection)
    page.route("**/api/ai/auth/**", legacy_auth)
    page.reload()
    expect(startup_pill).to_be_visible()
    startup_pill.click()
    # Explicit None persisted a server-side pause. A new dialog must
    # start in browse-only, not silently enable model access.
    expect(startup_provider).to_have_attribute("data-value", "none")
    expect(startup_provider).to_be_enabled()
    expect(startup_dialog.get_by_role("button", name="Connect", exact=True)).to_have_count(0)
    paused = page.request.get(master_url).json()
    assert paused["enabled"] is False
    # Explicitly resume selection in the UI; unverified Personal remains
    # fenced until authorization and successful server enable.
    startup_provider.click()
    page.get_by_role("option", name="ChatGPT", exact=True).click()
    expect(startup_provider).to_have_attribute("data-value", "chatgpt")
    expect(startup_provider).to_be_enabled()
    expect(startup_provider).to_have_attribute("data-value", "chatgpt")
    expect(startup_dialog.get_by_role("button", name="Connect", exact=True)).to_be_enabled()
    saved_pending = page.request.get(master_url).json()
    assert saved_pending == paused, saved_pending
    assert not personal_calls
    # Window A has an unverified draft and a cached disabled admission
    # revision. Window B re-enables the real server setting independently.
    startup_provider.click()
    page.get_by_role("option", name="Gemini", exact=True).click()
    expect(
        startup_dialog.get_by_text(re.compile("Gemini requires administrator setup"))
    ).to_be_visible()
    expect(startup_provider).to_have_attribute("data-value", "gemini")
    startup_provider.click()
    page.get_by_role("option", name="ChatGPT", exact=True).click()
    expect(startup_provider).to_have_attribute("data-value", "chatgpt")
    expect(startup_dialog.get_by_text("Not connected", exact=True)).to_be_visible()
    expect(startup_dialog.get_by_role("button", name="Connect", exact=True)).to_be_enabled()
    paused = page.request.get(master_url).json()
    assert paused["enabled"] is False
    other = page.context.new_page()
    try:
        newer = other.request.post(
            master_url,
            data={"enabled": True, "expected_revision": paused["revision"]},
            headers={"Origin": BASE_URL},
        )
        assert newer.ok, newer.text()
        current = newer.json()
        assert current["enabled"] and current["revision"] != paused["revision"]
        with page.expect_response(
            lambda response: (
                response.url.endswith("/api/ai/local-selection")
                and response.request.method == "POST"
            )
        ) as stale_pause:
            startup_provider.click()
            page.get_by_role("option", name="None", exact=True).click()
        assert stale_pause.value.status == 409, stale_pause.value.text()
        expect(startup_dialog.get_by_role("alert")).to_contain_text(
            "Model selection could not be confirmed"
        )
        assert not personal_calls
        assert page.request.get(master_url).json() == current
        expect(startup_provider).to_be_disabled()
    finally:
        other.close()
    startup_dialog.get_by_role("button", name="Close model provider").click()
    startup_pill.click()
    expect(startup_provider).to_have_attribute("data-value", "chatgpt")
    expect(startup_dialog.get_by_role("button", name="Connect", exact=True)).to_be_enabled()
    startup_dialog.get_by_role("button", name="Connect", exact=True).click()
    expect(startup_dialog.get_by_text("fixture@example.invalid", exact=True)).to_be_visible()
    expect(startup_dialog).to_be_visible()
    expect(startup_dialog.get_by_role("button", name="Change account", exact=True)).to_be_enabled()
    assert page.request.get(master_url).json()["enabled"] is True
    assert personal_calls == ["/api/ai/auth/begin", "/api/ai/auth/attempt/fixture-personal-attempt"]
    startup_dialog.screenshot(path="/tmp/provider-ui-local-connected.png")
    startup_provider.click()
    page.get_by_role("option", name="None", exact=True).click()
    expect(startup_provider).to_have_attribute("data-value", "none")
    expect(page.locator('summary[aria-label="Model provider"]')).to_have_text("No model provider")
    assert page.request.get(master_url).json()["enabled"] is False
    startup_provider.click()
    page.get_by_role("option", name="ChatGPT", exact=True).click()
    expect(startup_provider).to_have_attribute("data-value", "chatgpt")
    expect(page.locator('summary[aria-label="Model provider"]')).to_have_text(
        "Connected to ChatGPT"
    )
    assert page.request.get(master_url).json()["enabled"] is True
    startup_provider.click()
    page.get_by_role("option", name="Gemini", exact=True).click()
    expect(
        startup_dialog.get_by_text(re.compile("Gemini requires administrator setup"))
    ).to_be_visible()
    startup_dialog.screenshot(path="/tmp/provider-ui-local-gemini.png")
    startup_provider.click()
    page.get_by_role("option", name="ChatGPT", exact=True).click()
    expect(startup_provider).to_have_attribute("data-value", "chatgpt")
    expect(startup_dialog.get_by_role("button", name="Change account", exact=True)).to_be_enabled()
    expect(startup_dialog).to_be_visible()
    assert page.request.get(master_url).json()["enabled"] is True
    startup_dialog.get_by_role("button", name="Close model provider").click()
    expect(startup_dialog).to_have_count(0)
    assert len(personal_calls) == 2
    # Synthetic issued-admin status and subscription health for the UI
    # contract only. The real authenticated endpoint/eligibility is covered
    # separately by backend acceptance; no production account is claimed.
    sponsor_state = {"mode": "personal", "eligible": True}
    sponsor_reads = []
    sponsor_writes = []

    def local_admin_status(route):
        result = route.fetch(url=route.request.url.replace(BASE_URL, FIXTURE_URL)).json()
        result.update(
            enabled=True,
            ready=True,
            authenticated=True,
            target="local",
            mock_auth=False,
            user={"email": "admin@example.invalid", "role": "admin"},
            account={
                "identity": {"email": "admin@example.invalid", "verified": True},
                "access": {"status": "authorized", "role": "admin"},
                "workspace": {"available": True, "id": "fixture-workspace"},
                "model_access": {"mode": sponsor_state["mode"], "connection": "connected"},
                "sponsorship": {"eligible": sponsor_state["eligible"], "forced": False},
            },
        )
        route.fulfill(json=result)

    def local_sponsor_health(route):
        sponsor_reads.append(route.request.method)
        if not sponsor_state["eligible"]:
            route.fulfill(status=403, json={"error": "Not eligible"})
            return
        route.fulfill(
            json={
                "mode": "sponsored",
                "provider": "chatgpt",
                "status": "connected",
                "label": "Connected to ChatGPT",
                "guidance": "",
                "checked_at": None,
            }
        )

    def local_sponsor_choice(route):
        body = route.request.post_data_json
        assert sponsor_state["eligible"] and body == {"mode": "sponsored"}, body
        sponsor_writes.append(body)
        sponsor_state["mode"] = "sponsored"
        route.fulfill(json={"mode": "sponsored"})

    page.route("**/api/cloud-auth/status", local_admin_status)
    page.route("**/api/cloud-research/connection", local_sponsor_health)
    page.route("**/api/ai/mode", local_sponsor_choice)
    page.reload()
    expect(startup_pill).to_be_visible()
    startup_pill.click()
    startup_provider.click()
    page.get_by_role("option", name="Sponsored", exact=True).click()
    expect(startup_dialog.get_by_text(re.compile("Unlimited"))).to_be_visible()
    expect(
        startup_dialog.get_by_text(re.compile("administrator setup|GEMINI_|GOOGLE_"))
    ).to_have_count(0)
    expect(startup_dialog).to_be_visible()
    expect(startup_dialog.get_by_text(re.compile("Not currently verified"))).to_have_count(0)
    expect(startup_provider).to_have_attribute("data-value", "chatgpt_sponsored")
    expect(startup_provider).to_be_enabled()
    expect(
        startup_dialog.get_by_text("Model access is paused until a verified provider is selected.")
    ).to_have_count(0)
    assert page.request.get(master_url).json()["enabled"] is True
    assert sponsor_reads and sponsor_writes == [{"mode": "sponsored"}], sponsor_writes
    startup_dialog.screenshot(path="/tmp/provider-ui-local-sponsored.png")
    startup_dialog.get_by_role("button", name="Close model provider").click()
    startup_pill.click()
    expect(startup_provider).to_have_attribute("data-value", "chatgpt_sponsored")
    assert len(sponsor_writes) == 1
    startup_dialog.get_by_role("button", name="Close model provider").click()
    page.unroute("**/api/cloud-auth/status", local_admin_status)
    page.unroute("**/api/cloud-research/connection", local_sponsor_health)
    page.unroute("**/api/ai/mode", local_sponsor_choice)
    page.unroute(connection_route, legacy_connection)
    page.unroute("**/api/ai/auth/**", legacy_auth)
    page.route("**/api/cloud-auth/status", cloud_status)
    page.route(re.compile(r"/api/ai/providers(?:/.*)?$"), provider_api)
    page.route("**/api/ai/gemini/**", provider_api)
    page.route("**/api/ai/personal/stage/**", provider_api)
    page.route("**/api/projects/research-presence?*", lambda route: route.fulfill(status=204))
    page.goto(BASE_URL)
    pill = page.get_by_role("combobox", name="Provider · ChatGPT", exact=True)
    expect(pill).to_be_visible()
    pill.click()
    menu = page.get_by_role("listbox", name="Provider", exact=True)
    expect(menu.get_by_role("option", name="Claude · Not yet supported")).to_be_disabled()
    menu.get_by_role("option", name="ChatGPT", exact=True).focus()
    page.keyboard.press("ArrowDown")
    # Disabled Claude is skipped even when it is adjacent in the menu.
    expect(menu.get_by_role("option", name="Gemini", exact=True)).to_be_focused()
    page.keyboard.press("Escape")
    expect(pill).to_be_focused()

    def open_gemini():
        pill.click()
        menu.get_by_role("option", name="Gemini", exact=True).click()
        dialog = page.get_by_role("dialog", name="Connect to Gemini")
        expect(dialog).to_be_visible()
        dialog.get_by_role("button", name="Choose Google account", exact=True).click()
        return dialog

    dialog = open_gemini()
    expect(dialog.get_by_role("combobox", name="Google Cloud project")).to_have_attribute(
        "data-value", "sample-project-a"
    )
    expect(dialog.get_by_role("button", name="Connect", exact=True)).to_be_enabled()
    assert count("gemini/confirm") == 0
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).to_have_count(0)
    expect(pill).to_be_focused()
    assert ("gemini/cancel", {"pending_id": "pending-1"}) in calls
    assert state["selected"] == personal["connection_id"]

    state["scenario"] = "multiple"
    dialog = open_gemini()
    expect(dialog.get_by_text("Google account: fixture-b@example.invalid")).to_be_visible()
    expect(dialog.get_by_role("button", name="Connect", exact=True)).to_be_disabled()
    dialog.get_by_role("combobox", name="Google Cloud project").click()
    page.get_by_role("option", name="Sample B (sample-project-b)").click()
    expect(dialog.get_by_role("button", name="Connect", exact=True)).to_be_enabled()
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).to_have_count(0)
    assert count("gemini/confirm") == 0

    state["scenario"] = "waiting"
    # A blocked popup uses a manual fallback; otherwise Connect opens the
    # chooser itself and must not present a redundant second control.
    page.evaluate("window.__sigma_originalOpen = window.open; window.open = () => null")
    dialog = open_gemini()
    expect(dialog.get_by_text("Waiting for Google account authorization…")).to_be_visible()
    expect(dialog.get_by_role("link", name="Open Google account chooser")).to_be_visible()
    page.evaluate("window.open = window.__sigma_originalOpen")
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).to_have_count(0)
    assert ("gemini/cancel", {"attempt_id": "attempt-3"}) in calls

    state["scenario"] = "late_start"
    with page.expect_request("**/api/ai/gemini/start"):
        dialog = open_gemini()
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    expect(dialog).to_have_count(0)
    late_route, late_result = late_starts.pop()
    with page.expect_request("**/api/ai/gemini/cancel"):
        late_route.fulfill(json=late_result)
    assert count("gemini/confirm") == 0

    state["scenario"] = "manual"
    dialog = open_gemini()
    expect(dialog.get_by_role("alert")).to_contain_text("Google Cloud projects could not be listed")
    expect(dialog.get_by_role("combobox", name="Google Cloud project")).to_have_count(0)
    expect(dialog.get_by_role("textbox", name="Google Cloud project ID")).to_have_count(0)
    dialog.get_by_role("checkbox", name="Enter project ID manually").check()
    dialog.get_by_role("textbox", name="Google Cloud project ID").fill("../invalid")
    expect(dialog.get_by_role("button", name="Connect", exact=True)).to_be_disabled()
    dialog.get_by_role("textbox", name="Google Cloud project ID").fill("manual-project")
    dialog.get_by_role("button", name="Connect", exact=True).click()
    expect(dialog).to_have_count(0)
    gemini_pill = page.get_by_role("combobox", name="Provider · Gemini", exact=True)
    expect(gemini_pill).to_be_visible()
    expect(gemini_pill).to_contain_text("manual-project")
    assert count("gemini/confirm") == 1
    model = page.locator(".home-account-grid .global-model-pill")
    expect(model).to_contain_text("Fixture Gemini A")
    expect(model).to_contain_text("Dynamic A")
    state["preference_conflict"] = True
    model.focus()
    page.keyboard.press("ArrowDown")
    expect(model).to_contain_text("Dynamic B")
    expect(
        page.get_by_text("Model preference could not be confirmed. Check the saved selection.")
    ).to_be_visible()
    model.click(position={"x": 10, "y": 5})
    expect(page.get_by_role("group", name="Confirm higher model cost")).to_have_count(0)
    expect(model).to_contain_text("Fixture Gemini B")
    assert preferences["gemini-fixture"] == ("fixture-gemini-b", "dynamic-b")

    # A committed preference followed by an unavailable catalog is a
    # read-only recovery case, not an unresolved mutation. Keep inventory
    # revision constant so a component remount cannot mask this regression.
    inventory_revision = state["revision"]
    preference_path = "providers/gemini-fixture/preferences"
    previous_writes = count(preference_path)
    state["catalog_failure_after_commit"] = True
    model.focus()
    page.keyboard.press("ArrowDown")
    expect(
        page.get_by_text(
            "Model preference saved; catalog unavailable. Retry to read the saved selection."
        )
    ).to_be_visible()
    expect(model).to_be_disabled()
    assert state["revision"] == inventory_revision
    assert count(preference_path) == previous_writes + 1
    assert preferences["gemini-fixture"] == ("fixture-gemini-b", "dynamic-a")
    state["catalog_failure"] = False
    page.locator(".global-model-error").get_by_role("button", name="Retry").click()
    expect(model).to_contain_text("Dynamic A")
    expect(model).to_be_enabled()
    assert count(preference_path) == previous_writes + 1

    for width in (390, 320, 1280):
        page.set_viewport_size({"width": width, "height": 850})
        gemini_pill.click()
        expect(menu).to_be_visible()
        assert menu.evaluate(
            "m => m.getBoundingClientRect().right <= innerWidth && m.getBoundingClientRect().left >= 0"
        )
        page.keyboard.press("Escape")

    gemini_pill.click()
    menu.get_by_role("option", name="ChatGPT", exact=True).click()
    expect(pill).to_be_visible()
    expect(model).to_contain_text("Personal model")
    pill.click()
    menu.get_by_role("option", name="Disconnect Gemini", exact=True).click()
    expect(page.get_by_role("dialog", name="Disconnect Gemini?")).to_have_count(0)
    expect(pill).to_be_visible()
    assert count("gemini/disconnect") == 1
    assert state["selected"] == personal["connection_id"]
    # Connection can be established again with the same account/project flow.
    state["scenario"] = "manual"
    dialog = open_gemini()
    dialog.get_by_role("checkbox", name="Enter project ID manually").check()
    dialog.get_by_role("textbox", name="Google Cloud project ID").fill("manual-project")
    dialog.get_by_role("button", name="Connect", exact=True).click()
    expect(gemini_pill).to_be_visible()
    expect(model).to_contain_text("Fixture Gemini B")
    gemini_pill.click()
    menu.get_by_role("option", name="Disconnect Gemini", exact=True).click()
    expect(page.get_by_role("dialog", name="Disconnect Gemini?")).to_have_count(0)
    expect(pill).to_be_visible()
    expect(model).to_contain_text("Personal model")
    assert count("gemini/disconnect") == 2
    pill.click()
    menu.get_by_role("option", name="Sponsored", exact=True).click()
    sponsor_pill = page.get_by_role("combobox", name="Provider · Sponsored", exact=False)
    expect(sponsor_pill).to_be_visible()
    expect(sponsor_pill.locator(".sponsored-allowance-inline")).to_be_visible()
    sponsor_pill.click()
    menu.get_by_role("option", name="ChatGPT", exact=True).click()
    expect(pill).to_be_visible()
    pill.click()
    menu.get_by_role("option", name="Use automatic selection", exact=True).click()
    expect(pill).to_be_visible()
    assert state["mode"] == "auto"
    state["inventory_failure"] = True
    page.reload()
    expect(page.get_by_text("Provider status unavailable", exact=True)).to_be_visible()
    expect(model).to_have_count(0)
    assert page.get_by_role("combobox", name="Provider · ChatGPT", exact=True).count() == 0
    # Recover through the same explicit refresh event used by the UI. The
    # status summary can disappear as soon as any authoritative read succeeds.
    with page.expect_request(re.compile(r"/api/ai/providers$")):
        page.get_by_label("Provider status unavailable", exact=True).click()
    expect(page.get_by_text("Provider status unavailable", exact=True)).to_be_visible()
    state["inventory_failure"] = False
    page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
    expect(pill).to_be_visible()

    # Losing a previously advertised marker is not authoritative legacy.
    state["capability"] = False
    page.evaluate("window.dispatchEvent(new Event('sigma-cloud-auth-refresh'))")
    expect(page.get_by_text("Provider status unavailable", exact=True)).to_be_visible()
    expect(model).to_have_count(0)
    state["capability"] = True
    page.evaluate("window.dispatchEvent(new Event('sigma-cloud-auth-refresh'))")
    expect(pill).to_be_visible()

    # A late confirm from the old session must not select a connection in
    # the newly mounted session. Server fixtures never transfer that grant.
    state["scenario"] = "late_confirm"
    dialog = open_gemini()
    expect(dialog.get_by_role("button", name="Connect", exact=True)).to_be_enabled()
    select_count = count("providers/select")
    with page.expect_request("**/api/ai/gemini/confirm"):
        dialog.get_by_role("button", name="Connect", exact=True).click()
    state["session_generation"] = "fixture-session-b"
    page.evaluate("window.dispatchEvent(new Event('sigma-cloud-auth-refresh'))")
    expect(dialog).to_have_count(0)
    expect(pill).to_be_visible()
    late_route, late_result = late_confirms.pop()
    # Browser abort may already have cancelled this HTTP exchange.
    try:
        late_route.fulfill(json=late_result)
    except PlaywrightError as error:
        if not any(
            message in str(error).lower()
            for message in (
                "invalid interceptionid",
                "invalid interception id",
                "request is already handled",
                "request was canceled",
                "request was cancelled",
            )
        ):
            raise
        print(f"Old-session confirmation response discarded by browser: {error}")
    expect(model).to_contain_text("Personal model")
    assert count("providers/select") == select_count
    assert state["selected"] == personal["connection_id"]

    # 503 might be a lost response to a committed operation; a later GET
    # is not proof of settlement. Keep the old session fenced.
    state["selection_uncertain"] = True
    pill.click()
    menu.get_by_role("option", name="Sponsored", exact=True).click()
    expect(page.get_by_text(re.compile("Provider change outcome is unresolved"))).to_be_visible()
    expect(model).to_have_count(0)
    select_count = count("providers/select")
    operation_id = next(key for key, value in receipts.items() if value["status"] == "pending")
    state["selection_uncertain"] = False
    page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
    expect(page.get_by_text(re.compile("Provider change outcome is unresolved"))).to_be_visible()
    assert count("providers/select") == select_count
    page.reload()
    expect(page.get_by_text("Provider status unavailable", exact=True)).to_be_visible()
    expect(model).to_have_count(0)
    # Delayed commit after response loss and an earlier read; only the
    # matching applied receipt permits adoption of the changed inventory.
    state.update(selected=sponsored["connection_id"], mode="explicit")
    state["revision"] += 1
    receipts[operation_id]["status"] = "applied"
    page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
    expect(sponsor_pill).to_be_visible()
    assert count("providers/select") == select_count
    # Explicit configuration is a separate, opt-in server contract. No old
    # immediate selection or two-write Gemini confirmation is permitted.
    state.update(explicit_selection=True, mode="explicit", selected=personal["connection_id"])
    page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
    role_pill = page.get_by_role("group", name=re.compile(r"^Primary ·"))
    expect(role_pill).to_be_visible()
    role_pill.get_by_role("button", name="Open Primary model provider").click()
    dialog = page.get_by_role("dialog", name="Model provider")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_role("button", name="Use selected provider")).to_have_count(0)
    provider = dialog.get_by_role("combobox", name="Provider", exact=True)
    expect(dialog.get_by_role("checkbox", name="Enable model selection")).to_have_count(0)
    expect(provider).to_have_attribute("data-value", "chatgpt")
    # This compatibility fixture omits the Secondary DTO when unconfigured.
    # dual_pmt_settings.py covers the genuine unconfigured Secondary tab.
    expect(page.get_by_role("group", name=re.compile(r"^Secondary ·"))).to_have_count(0)
    # Dual PMT roles each have a full two-line pill; the rightmost anchor
    # is reserved for Secondary while Primary moves to its left.
    dialog.get_by_role("button", name="Close model provider").click()
    state["secondary"] = sponsored["connection_id"]
    state["revision"] += 1
    page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
    primary_pill = page.get_by_role("group", name=re.compile(r"^Primary ·"))
    secondary_pill = page.get_by_role("group", name=re.compile(r"^Secondary ·"))
    expect(primary_pill.locator(".provider-role-pill-top")).to_have_text("ChatGPT")
    expect(secondary_pill.locator(".provider-role-pill-top")).to_have_text("Sponsored")
    expect(primary_pill).to_have_accessible_name(re.compile(r"^Primary · ChatGPT;"))
    expect(secondary_pill).to_have_accessible_name(re.compile(r"^Secondary · Sponsored;"))
    expect(primary_pill).to_contain_text("Personal model · High")
    expect(secondary_pill.locator(".provider-role-pill-bottom")).not_to_have_text(
        "Checking models…"
    )
    for item in (primary_pill, secondary_pill):
        alignment = item.evaluate(
            """pill => {
                const provider = pill.querySelector(".provider-role-pill-top > span:last-child");
                const model = pill.querySelector(".provider-role-pill-bottom");
                const range = document.createRange();
                range.selectNodeContents(model.firstChild);
                return Math.abs(provider.getBoundingClientRect().left
                    - range.getBoundingClientRect().left);
            }"""
        )
        assert alignment <= 2, f"Model line must align with provider text: {alignment}px"
    bounds = [item.bounding_box() for item in (primary_pill, secondary_pill)]
    assert all(bounds) and bounds[0]["x"] < bounds[1]["x"], bounds

    def expect_rightmost_width():
        page.wait_for_function(
            """() => {
                const column = document.querySelector(
                    ".sigma-header-account-column:has(.provider-role-pill-group)"
                );
                const pills = column?.querySelectorAll(".provider-role-pill-surface");
                if (!pills?.length) return false;
                const width = Number.parseFloat(column.style.getPropertyValue(
                    "--sigma-right-role-pill-width"
                ));
                return Math.abs(width - pills[pills.length - 1].getBoundingClientRect().width) <= 1;
            }"""
        )

    expect_rightmost_width()
    original_connections = state["connections"]
    # Mismatched requested/effective IDs are rejected by inventoryValue before
    # rendering; the pure visibility predicate covers that defensive case.
    for effective, connections in (
        (None, original_connections),
        (sponsored["connection_id"], [c for c in original_connections if c != sponsored]),
        (
            sponsored["connection_id"],
            [
                {**c, "availability": "unavailable"} if c == sponsored else c
                for c in original_connections
            ],
        ),
    ):
        state.update(secondary_effective=effective, connections=connections)
        state["revision"] += 1
        page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
        expect(secondary_pill).to_have_count(0)
        expect(primary_pill).to_be_visible()
        expect_rightmost_width()
        if effective is None:
            # A configured but unbound Secondary has no header pill, yet its
            # genuine dual-PMT settings tab remains available for recovery.
            primary_pill.get_by_role("button", name="Open Primary model provider").click()
            expect(dialog.get_by_role("tab", name="Secondary")).to_be_visible()
            dialog.get_by_role("button", name="Close model provider").click()
            expect(dialog).to_have_count(0)
        state.pop("secondary_effective")
        state["connections"] = original_connections
        state["revision"] += 1
        page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
        expect(secondary_pill).to_be_visible()
        expect_rightmost_width()

    secondary_pill.get_by_role("button", name="Open Secondary model provider").click()
    expect(dialog.get_by_role("tab", name="Secondary")).to_have_attribute("aria-selected", "true")
    expect(dialog.get_by_role("combobox", name="Model")).to_be_visible()
    expect(dialog.get_by_role("combobox", name="Thinking")).to_be_visible()
    expect(dialog.get_by_role("button", name="Swap with Primary")).to_be_enabled()
    before_swap = count("providers/swap")
    dialog.get_by_role("button", name="Swap with Primary").click()
    expect(primary_pill).to_contain_text("Sponsored")
    assert count("providers/swap") == before_swap + 1
    expect(secondary_pill).to_contain_text("ChatGPT")
    dialog.get_by_role("button", name="Close model provider").click()
    # Cross-feature Mode acceptance against the actual UI and intercepted API.
    state["mode_fixture"] = True
    saved_sponsor_pref = preferences.get(sponsored["connection_id"])
    preferences[sponsored["connection_id"]] = ("top", "high")
    mode_preferences[sponsored["connection_id"]] = "standard"
    state["revision"] += 1
    page.reload()
    expect(primary_pill.locator(".provider-role-pill-bottom")).to_contain_text("Top $$ · High")
    mode_path = "providers/" + sponsored["connection_id"] + "/preferences"
    standard_width = primary_pill.bounding_box()["width"]
    standard_writes = count(mode_path)
    for action, tooltip in (
        ("Cycle Primary model", "Click to rotate to a higher model"),
        ("Cycle Primary thinking", "Click to rotate to higher thinking"),
    ):
        expect(primary_pill.get_by_role("button", name=action, exact=True)).to_have_attribute(
            "data-tooltip", tooltip
        )
    for action in ("Open Primary model provider", "Cycle Primary model", "Cycle Primary thinking"):
        hit_target = primary_pill.get_by_role("button", name=action, exact=True)
        hit_target.hover()
        expect(hit_target).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    page.mouse.move(0, 0)
    primary_pill.evaluate(
        """pill => {
            window.__sigmaPillRotations = [];
            const observer = new MutationObserver(records => {
                for (const record of records) {
                    if (record.target.hasAttribute("data-previous")) {
                        window.__sigmaPillRotations.push(record.target.dataset.part);
                    }
                }
            });
            observer.observe(pill, {
                subtree: true, attributes: true, attributeFilter: ["data-previous"]
            });
            window.__sigmaPillRotationObserver = observer;
        }"""
    )
    for model_label in ("Low $", "Middle $", "Top $$"):
        primary_pill.get_by_role("button", name="Cycle Primary model").click()
        expect(primary_pill.locator(".provider-role-pill-bottom")).to_contain_text(
            model_label + " · High"
        )
        expect(page.get_by_role("group", name="Confirm higher model cost")).to_have_count(0)
        assert abs(primary_pill.bounding_box()["width"] - standard_width) <= 1
    page.wait_for_function("window.__sigmaPillRotations.length >= 3")
    assert page.evaluate("window.__sigmaPillRotations") == ["model"] * 3
    for thinking_label in ("Medium", "High"):
        thinking_cycle = primary_pill.get_by_role("button", name="Cycle Primary thinking")
        expect(thinking_cycle).to_be_enabled()
        thinking_cycle.press("Enter")
        expect(primary_pill.locator(".provider-role-pill-bottom")).to_contain_text(
            "Top $$ · " + thinking_label
        )
        assert preferences[sponsored["connection_id"]][0] == "top"
    assert count(mode_path) == standard_writes + 5
    page.wait_for_function("window.__sigmaPillRotations.length >= 5")
    assert page.evaluate("window.__sigmaPillRotations") == ["model"] * 3 + ["thinking"] * 2
    page.evaluate("window.__sigmaPillRotationObserver.disconnect()")
    primary_pill.get_by_role("button", name="Open Primary model provider").click()
    mode_picker = dialog.get_by_role("checkbox", name="Enable when available", exact=True)
    expect(mode_picker).not_to_be_checked()
    expect(dialog.get_by_role("region", name="Connection summary")).to_contain_text("Standard mode")
    mode_path = "providers/" + sponsored["connection_id"] + "/preferences"
    mode_picker.focus()
    page.keyboard.press("Space")
    expect(mode_picker).to_be_checked()
    expect(dialog.get_by_role("region", name="Connection summary")).to_contain_text("Pro mode")
    assert [body for name, body in calls if name == mode_path][-1]["prefer_pro"] is True
    dialog.get_by_role("button", name="Close model provider").click()
    expect(primary_pill.locator(".provider-role-pill-bottom")).to_contain_text(
        "Top $$ · High · Pro"
    )
    original_width = primary_pill.bounding_box()["width"]
    original_writes = count(mode_path)
    model_cycle = primary_pill.get_by_role("button", name="Cycle Primary model")
    expect(model_cycle).to_be_enabled()
    model_cycle.press("Enter")
    expect(primary_pill.locator(".provider-role-pill-bottom")).to_contain_text("Low $ · High · Pro")
    assert count(mode_path) == original_writes + 1
    assert [body for name, body in calls if name == mode_path][-1]["prefer_pro"] is True
    assert abs(primary_pill.bounding_box()["width"] - original_width) <= 1
    model_cycle = primary_pill.get_by_role("button", name="Cycle Primary model")
    expect(model_cycle).to_be_enabled()
    model_cycle.press("Enter")
    expect(primary_pill.locator(".provider-role-pill-bottom")).to_contain_text("Middle $ · High")
    expect(primary_pill.locator(".provider-role-pill-bottom")).not_to_contain_text("· Pro")
    assert [body for name, body in calls if name == mode_path][-1]["prefer_pro"] is True
    primary_pill.get_by_role("button", name="Open Primary model provider").click()
    expect(mode_picker).to_be_checked()
    expect(dialog.get_by_role("region", name="Connection summary")).to_contain_text("Standard mode")
    dialog.get_by_role("button", name="Close model provider").click()
    expect(model_cycle).to_be_enabled()
    model_cycle.press("Enter")
    expect(page.get_by_role("group", name="Confirm higher model cost")).to_have_count(0)
    expect(primary_pill.locator(".provider-role-pill-bottom")).to_contain_text(
        "Top $$ · High · Pro"
    )
    assert count(mode_path) == original_writes + 3
    primary_pill.get_by_role("button", name="Open Primary model provider").click()
    dialog.get_by_role("button", name="Swap with Secondary").click()
    expect(secondary_pill.locator(".provider-role-pill-bottom")).to_contain_text(
        "Top $$ · High · Pro"
    )
    assert pro_preferences[sponsored["connection_id"]] is True
    dialog.get_by_role("button", name="Close model provider").click()
    secondary_width = secondary_pill.bounding_box()["width"]
    secondary_pill.get_by_role("button", name="Cycle Secondary model").click()
    expect(secondary_pill.locator(".provider-role-pill-bottom")).to_contain_text(
        "Low $ · High · Pro"
    )
    secondary_write = [body for name, body in calls if name == mode_path][-1]
    assert secondary_write["slot"] == "secondary" and secondary_write["prefer_pro"] is True
    assert abs(secondary_pill.bounding_box()["width"] - secondary_width) <= 1
    secondary_pill.get_by_role("button", name="Cycle Secondary model").click()
    expect(secondary_pill.locator(".provider-role-pill-bottom")).to_contain_text("Middle $ · High")
    expect(secondary_pill.locator(".provider-role-pill-bottom")).not_to_contain_text("· Pro")
    secondary_pill.get_by_role("button", name="Cycle Secondary model").click()
    expect(page.get_by_role("group", name="Confirm higher model cost")).to_have_count(0)
    expect(secondary_pill.locator(".provider-role-pill-bottom")).to_contain_text(
        "Top $$ · High · Pro"
    )
    for thinking_label in ("Medium", "High"):
        secondary_pill.get_by_role("button", name="Cycle Secondary thinking").click()
        expect(secondary_pill.locator(".provider-role-pill-bottom")).to_contain_text(
            "Top $$ · " + thinking_label + " · Pro"
        )
        secondary_write = [body for name, body in calls if name == mode_path][-1]
        assert secondary_write["slot"] == "secondary" and secondary_write["prefer_pro"] is True
        assert secondary_write["model_id"] == "top"
    secondary_pill.get_by_role("button", name="Open Secondary model provider").click()
    expect(mode_picker).to_be_checked()
    # A rejected mode change must preserve the actual saved Pro selection.
    state["mode_reject"] = True
    rejected_writes = count(mode_path)
    # Click requests the change; check() incorrectly requires the rejected
    # radio selection to remain checked after the controlled UI rolls back.
    mode_picker.click()
    expect(dialog.get_by_role("alert")).to_contain_text(
        "Selection was rejected. Close and reopen to refresh saved settings."
    )
    expect(mode_picker).to_have_count(0)
    expect(dialog.get_by_role("combobox", name="Provider", exact=True)).to_be_disabled()
    expect(dialog.get_by_role("tab", name="Primary", exact=True)).to_be_disabled()
    expect(dialog.get_by_role("button", name="Swap with Primary")).to_be_disabled()
    expect(dialog.get_by_role("button", name="Test model", exact=True)).to_have_count(0)
    expect(secondary_pill.locator(".provider-role-pill-bottom")).to_contain_text(
        "Top $$ · High · Pro"
    )
    assert count(mode_path) == rejected_writes + 1
    assert pro_preferences[sponsored["connection_id"]] is True
    dialog.get_by_role("button", name="Close model provider").click()
    page.reload()
    secondary_pill.get_by_role("button", name="Open Secondary model provider").click()
    expect(mode_picker).to_be_checked()
    # Applied response with inconsistent mode readback must not be accepted.
    state["mode_bad_readback"] = True
    mode_thinking = dialog.get_by_role("combobox", name="Thinking", exact=True)
    mode_thinking.click()
    page.get_by_role("listbox", name="Thinking").get_by_role(
        "option", name="Medium", exact=True
    ).click()
    expect(dialog.get_by_role("alert")).to_contain_text(
        "Selection saved; current status could not be read"
    )
    expect(dialog.get_by_role("combobox", name="Provider", exact=True)).to_be_disabled()
    expect(dialog.get_by_role("button", name="Test model", exact=True)).to_have_count(0)
    assert pro_preferences[sponsored["connection_id"]] is True
    dialog.get_by_role("button", name="Close model provider").click()
    page.reload()
    expect(secondary_pill.locator(".provider-role-pill-bottom")).to_contain_text(
        "Top $$ · Medium · Pro"
    )
    # Loss of Pro capability resolves to Standard before a new attempt,
    # without erasing the explicit opportunistic preference or writing on read.
    state["mode_revoked"] = True
    state["revision"] += 1
    page.reload()
    expect(secondary_pill.locator(".provider-role-pill-bottom")).to_contain_text("Top $$ · Medium")
    expect(secondary_pill.locator(".provider-role-pill-bottom")).not_to_contain_text("· Pro")
    revoked_writes = count(mode_path)
    expect(secondary_pill.get_by_role("button", name="Cycle Secondary model")).to_be_enabled()
    secondary_pill.get_by_role("button", name="Open Secondary model provider").click()
    expect(dialog).to_be_visible()
    expect(mode_picker).to_be_checked()
    expect(dialog.get_by_role("region", name="Connection summary")).to_contain_text("Standard mode")
    assert count(mode_path) == revoked_writes
    assert pro_preferences[sponsored["connection_id"]] is True
    dialog.get_by_role("button", name="Close model provider").click()
    # Native ChatGPT can record the preference without pretending that Pro
    # is supported or automatically sending a model test for unchanged PMT.
    primary_pill.get_by_role("button", name="Open Primary model provider").click()
    expect(mode_picker).not_to_be_checked()
    before_tests = count("providers/model-test/preview")
    mode_picker.click()
    expect(mode_picker).to_be_checked()
    expect(dialog.get_by_role("region", name="Connection summary")).to_contain_text("Standard mode")
    page.wait_for_timeout(1000)
    assert count("providers/model-test/preview") == before_tests
    assert pro_preferences[personal["connection_id"]] is True
    dialog.get_by_role("button", name="Close model provider").click()
    pro_preferences.clear()
    # Restore the original fixture, not a live preference.
    state["mode_revoked"] = False
    state["mode_fixture"] = False
    if saved_sponsor_pref is None:
        preferences.pop(sponsored["connection_id"], None)
    else:
        preferences[sponsored["connection_id"]] = saved_sponsor_pref
    state.update(secondary=None, selected=personal["connection_id"])
    state["revision"] += 1
    page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
    expect(secondary_pill).to_have_count(0)
    expect_rightmost_width()
    role_pill.get_by_role("button", name="Open Primary model provider").click()
    # As above, this compatibility inventory has no Secondary DTO.
    expect(provider).to_have_attribute("data-value", "chatgpt")
    before = count("providers/select")
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/ai/providers/select") and response.request.method == "POST"
        )
    ) as disabled:
        provider.click()
        page.get_by_role("option", name="None", exact=True).click()
    assert disabled.value.ok, disabled.value.text()
    expect(provider).to_have_attribute("data-value", "none")
    expect(provider).to_be_enabled()
    expect(dialog.get_by_text("ChatGPT account", exact=True)).to_have_count(0)
    assert state["mode"] == "browse" and state["selected"] == personal["connection_id"]
    assert count("providers/select") == before + 1
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    expect(role_pill).to_contain_text("Model unavailable")
    role_pill.get_by_role("button", name="Open Primary model provider").click()
    expect(provider).to_have_attribute("data-value", "none")
    with page.expect_response(
        lambda response: (
            response.url.endswith("/api/ai/providers/select") and response.request.method == "POST"
        )
    ) as enabled:
        provider.click()
        page.get_by_role("option", name="ChatGPT", exact=True).click()
    assert enabled.value.ok, enabled.value.text()
    expect(provider).to_have_attribute("data-value", "chatgpt")
    expect(provider).to_be_enabled()
    assert state["model_selection_enabled"] is True
    provider.click()
    options = page.get_by_role("listbox", name="Provider", exact=True)
    assert options.get_by_role("option").all_text_contents() == [
        "None",
        "ChatGPT",
        "Gemini",
        "Sponsored",
    ]
    options.get_by_role("option", name="Sponsored", exact=True).click()
    expect(dialog.locator(".model-provider-billing")).to_have_count(0)
    expect(dialog.get_by_text("Allowance unavailable", exact=True)).to_have_count(0)
    expect(dialog.get_by_text("Unlimited", exact=True)).to_have_count(0)
    summary = dialog.get_by_role("region", name="Connection summary")
    expect(summary).to_contain_text("Primary uses Sponsored")
    expect(summary).to_contain_text("thinking")
    expect(provider).to_have_attribute("data-value", "chatgpt_sponsored")
    expect(provider).to_be_enabled()
    assert state["selected"] == sponsored["connection_id"]
    expect(dialog).to_be_visible()
    saved_revision = str(state["revision"])
    draft_select_count = count("providers/select")
    provider.click()
    options.get_by_role("option", name="Gemini", exact=True).click()
    expect(provider).to_have_attribute("data-value", "gemini")
    expect(dialog.get_by_role("button", name="Connect", exact=True)).to_be_enabled()
    assert state["model_selection_enabled"] is True
    assert inventory()["effective_connection_id"] == sponsored["connection_id"]
    assert str(state["revision"]) == saved_revision
    assert count("providers/select") == draft_select_count
    # A separate window shares the synthetic registered authority. Its
    # successful selection must make A's cached revision stale.
    old_starts = count("gemini/start")
    old_commits = count("gemini/commit-selection")
    other = page.context.new_page()
    try:
        other.route(BASE_URL + "/", lambda route: route.fulfill(body="<html></html>"))
        other.route(re.compile(r"/api/ai/providers(?:/.*)?$"), provider_api)
        other.goto(BASE_URL)
        reply = other.evaluate(
            """async body => {
              const response = await fetch('/api/ai/providers/select', {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify(body)
              });
              return {status: response.status, data: await response.json()};
            }""",
            {
                "operation_id": str(uuid4()),
                "expected_revision": saved_revision,
                "connection_id": sponsored["connection_id"],
                "model_selection_enabled": True,
            },
        )
        assert reply["status"] == 200, reply
        assert state["model_selection_enabled"] and str(state["revision"]) != saved_revision
        newer_revision = state["revision"]
        with page.expect_response(
            lambda response: (
                response.url.endswith("/api/ai/providers/select")
                and response.request.method == "POST"
            )
        ) as stale_pause:
            provider.click()
            options.get_by_role("option", name="None", exact=True).click()
        assert stale_pause.value.status == 409, stale_pause.value.text()
        expect(dialog.get_by_role("alert")).to_have_count(1)
        expect(dialog.get_by_role("alert").locator("p")).to_have_text(
            "Selection was rejected. Close and reopen to refresh saved settings."
        )
        expect(provider).to_be_disabled()
        expect(dialog.get_by_role("button", name="Connect", exact=True)).to_be_disabled()
        assert count("gemini/start") == old_starts
        assert count("gemini/commit-selection") == old_commits
        assert state["selected"] == sponsored["connection_id"]
        assert state["model_selection_enabled"] and state["revision"] == newer_revision
    finally:
        other.close()
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
    expect(role_pill).to_be_visible()
    role_pill.get_by_role("button", name="Open Primary model provider").click()
    provider.click()
    options.get_by_role("option", name="Gemini", exact=True).click()
    expect(dialog.get_by_role("button", name="Connect", exact=True)).to_be_enabled()
    assert inventory()["effective_connection_id"] == sponsored["connection_id"]
    # Recover an existing pending grant after 409; retry only the idempotent read.
    state["scenario"] = "multiple"
    state["gemini_resume_busy"] = True
    state["gemini_projects_busy"] = True
    initial_selection = inventory()["effective_connection_id"]
    before_start = count("gemini/start")
    before_read = count("gemini/projects")
    before_cancel = count("gemini/cancel")
    before_commit = count("gemini/commit-selection")
    dialog.get_by_role("button", name="Connect", exact=True).click()
    expect(dialog.get_by_text("fixture-b@example.invalid", exact=True)).to_be_visible()
    assert count("gemini/start") == before_start + 1
    assert count("gemini/projects") == before_read + 2
    assert count("gemini/resume") >= 2
    assert count("gemini/commit-selection") == before_commit
    assert inventory()["effective_connection_id"] == initial_selection
    # Direct parent changes must cancel the original staged grant. A failed
    # cancellation cannot expose a replacement branch or publish either payer.
    state["gemini_cancel_fail_once"] = True
    with page.expect_response(re.compile(r"/api/ai/gemini/cancel$")) as failed_cancel:
        provider.click()
        options.get_by_role("option", name="Sponsored", exact=True).click()
    assert failed_cancel.value.status == 503
    expect(dialog.get_by_role("alert")).to_contain_text("Provider selection could not be updated")
    expect(provider).to_have_attribute("data-value", "gemini")
    expect(dialog.get_by_role("combobox", name="Model", exact=True)).to_have_count(0)
    assert inventory()["effective_connection_id"] == initial_selection
    assert count("gemini/commit-selection") == before_commit
    assert count("gemini/cancel") == before_cancel + 1
    with page.expect_response(re.compile(r"/api/ai/gemini/cancel$")) as cancelled:
        provider.click()
        options.get_by_role("option", name="Sponsored", exact=True).click()
    assert cancelled.value.ok
    expect(provider).to_have_attribute("data-value", "chatgpt_sponsored")
    expect(dialog.get_by_role("combobox", name="Model", exact=True)).to_be_visible()
    assert count("gemini/cancel") == before_cancel + 2
    assert inventory()["effective_connection_id"] == initial_selection
    assert count("gemini/commit-selection") == before_commit
    # A late start response from the abandoned parent is cancelled, never
    # allowed to restore its project/model rows or publish a selection.
    state["scenario"] = "late_start"
    provider.click()
    options.get_by_role("option", name="Gemini", exact=True).click()
    with page.expect_request("**/api/ai/gemini/start"):
        dialog.get_by_role("button", name="Connect", exact=True).click()
    provider.click()
    options.get_by_role("option", name="Sponsored", exact=True).click()
    expect(provider).to_have_attribute("data-value", "chatgpt_sponsored")
    late_route, late_result = late_starts.pop()
    with page.expect_response(re.compile(r"/api/ai/gemini/cancel$")) as late_cancel:
        late_route.fulfill(json=late_result)
    assert late_cancel.value.ok
    assert ("gemini/cancel", {"attempt_id": late_result["attempt_id"]}) in calls
    expect(dialog.locator('[data-provider-step="Project"]')).to_have_count(0)
    expect(provider).to_have_attribute("data-value", "chatgpt_sponsored")
    assert inventory()["effective_connection_id"] == initial_selection
    assert count("gemini/commit-selection") == before_commit
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    state["scenario"] = "multiple"
    role_pill.get_by_role("button", name="Open Primary model provider").click()
    provider.click()
    options.get_by_role("option", name="Gemini", exact=True).click()
    dialog.get_by_role("button", name="Connect", exact=True).click()
    expect(dialog.get_by_text("fixture-b@example.invalid", exact=True)).to_be_visible()
    expect(dialog.get_by_role("textbox", name="Google Cloud project ID")).to_have_count(0)
    expect(dialog.get_by_role("combobox", name="Google Cloud project")).to_be_enabled()
    dialog.screenshot(path="/tmp/provider-ui-local-gemini-expanded.png")
    project_method = dialog.get_by_role("radiogroup", name="Project method")
    expect(project_method.get_by_role("radio", name="Select project")).to_be_checked()
    project_method.get_by_role("radio", name="Enter manually").check()
    expect(dialog.get_by_role("combobox", name="Google Cloud project")).to_have_count(0)
    expect(project_method.get_by_role("radio", name="Enter manually")).to_be_checked()
    field = dialog.get_by_role("textbox", name="Google Cloud project ID")
    radio_box, field_box = project_method.bounding_box(), field.bounding_box()
    assert radio_box and field_box
    assert field_box["y"] >= radio_box["y"] + radio_box["height"]
    assert abs(field_box["x"] - radio_box["x"]) <= 1
    field.fill("denied-project")
    expect(dialog.get_by_role("alert")).to_contain_text("Project verification failed")
    assert count("gemini/commit-selection") == 0
    assert inventory()["effective_connection_id"] == sponsored["connection_id"]
    before = count("providers/select")
    old_confirm = count("gemini/confirm")
    field.fill("manual-project")
    dialog.get_by_role("combobox", name="Gemini Model", exact=True).click()
    page.get_by_role("option", name="Fixture Gemini A · $", exact=True).click()
    assert count("gemini/commit-selection") == 0
    assert inventory()["effective_connection_id"] == sponsored["connection_id"]
    dialog.get_by_role("combobox", name="Gemini Thinking", exact=True).click()
    page.get_by_role("option", name="Dynamic A", exact=True).click()
    expect(dialog.get_by_text(re.compile("Google Cloud project: manual-project"))).to_be_visible()
    expect(dialog).to_be_visible()
    assert state["selected"] == "gemini-fixture" and state["model_selection_enabled"]
    assert count("providers/select") == before
    assert count("gemini/confirm") == old_confirm
    assert count("gemini/commit-selection") == 1
    accepted_pair = [body for name, body in calls if name == "gemini/commit-selection"][-1]
    assert (
        accepted_pair["project_id"],
        accepted_pair["model_id"],
        accepted_pair["thinking_id"],
    ) == ("manual-project", "fixture-gemini-a", "dynamic-a")
    assert preferences["gemini-fixture"] == ("fixture-gemini-a", "dynamic-a")
    model_picker = dialog.get_by_role("combobox", name="Model", exact=True)
    thinking_picker = dialog.get_by_role("combobox", name="Thinking", exact=True)
    expect(model_picker).to_be_visible()
    expect(thinking_picker).to_be_visible()
    positions = [item.bounding_box() for item in (model_picker, thinking_picker)]
    assert all(positions) and abs(positions[0]["x"] - positions[1]["x"]) < 2, positions
    assert positions[0]["y"] < positions[1]["y"], positions
    expect(dialog.get_by_role("button", name="Back", exact=True)).to_have_count(0)
    project_row = dialog.locator('[data-provider-step="Project"]')
    expect(project_row).to_be_visible()
    # Read actual inline baselines, not bounding-box centers: the label font
    # and right-side text have intentionally different sizes.
    baselines = page.evaluate("""() => {
      const root = document.querySelector('dialog.model-provider-dialog');
      function baseline(el) {
        const mark = document.createElement('span');
        mark.style.cssText = 'display:inline-block;width:0;height:0;vertical-align:baseline';
        el.append(mark);
        const y = mark.getBoundingClientRect().top;
        mark.remove();
        return y;
      }
      return ['Account', 'Project'].map(name => {
        const row = root.querySelector('[data-provider-step="' + name + '"]');
        const label = row.querySelector('.model-provider-step-label');
        const hint = row.querySelector('.model-provider-step-controls .settings-hint');
        return {
          delta: Math.abs(baseline(label) - baseline(hint)),
          gap: hint.getBoundingClientRect().left - label.getBoundingClientRect().right
        };
      });
    }""")
    assert all(row["delta"] <= 2 and row["gap"] >= 12 for row in baselines), baselines
    # An unchanged connected slot must update values without unmounting its
    # Model and Thinking controls during the preference save/refetch cycle.
    page.evaluate("""() => {
      const dialog = document.querySelector('dialog.model-provider-dialog');
      const model = dialog.querySelector('button[aria-label="Model"]');
      const thinking = dialog.querySelector('button[aria-label="Thinking"]');
      if (!model || !thinking) throw new Error('Missing Model/Thinking controls');
      const record = {model, thinking, removals: 0};
      record.observer = new MutationObserver(() => {
        if (!model.isConnected || !thinking.isConnected) record.removals++;
      });
      record.observer.observe(dialog, {childList: true, subtree: true});
      window.__sigmaControlsContinuity = record;
    }""")
    previous_thinking = thinking_picker.get_attribute("data-value")
    changed_thinking = "dynamic-a" if previous_thinking == "dynamic-b" else "dynamic-b"
    thinking_picker.click()
    page.get_by_role("listbox", name="Thinking").get_by_role(
        "option", name="Dynamic A" if changed_thinking == "dynamic-a" else "Dynamic B"
    ).click()
    expect(thinking_picker).to_have_attribute("data-value", changed_thinking)
    assert page.evaluate("""() => {
      const record = window.__sigmaControlsContinuity;
      record.observer.disconnect();
      const dialog = document.querySelector('dialog.model-provider-dialog');
      return record.removals === 0 && record.model.isConnected
        && record.thinking.isConnected
        && dialog.querySelector('button[aria-label="Model"]') === record.model
        && dialog.querySelector('button[aria-label="Thinking"]') === record.thinking;
    }"""), "Model/Thinking controls were removed and recreated during save"
    model_picker.click()
    model_list = page.get_by_role("listbox", name="Model", exact=True)
    model_labels = model_list.get_by_role("option").all_text_contents()
    assert "Fixture Gemini A" in model_labels[1], model_labels
    assert "Fixture Gemini B" in model_labels[2], model_labels
    page.keyboard.press("Escape")
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    expect(role_pill).to_be_visible()
    expect(role_pill.locator(".provider-role-pill-top")).to_have_text("Gemini")
    expect(role_pill.locator(".provider-role-pill-bottom")).to_contain_text("Fixture Gemini")
    expect(role_pill).to_have_accessible_name(re.compile(r"^Primary · Gemini;"))
    expect(model).to_have_count(0)
    # Changing to an already authorized provider applies live. Changing
    # the account preserves the payer until the new grant commits.
    role_pill.get_by_role("button", name="Open Primary model provider").click()
    provider.click()
    options.get_by_role("option", name="ChatGPT", exact=True).click()
    expect(provider).to_have_attribute("data-value", "chatgpt")
    expect(provider).to_be_enabled()
    expect(dialog.get_by_role("button", name="Change account...", exact=True)).to_be_disabled()
    expect(
        dialog.get_by_text(
            "ChatGPT account sign-in is unavailable in this SIGMA session.", exact=False
        )
    ).to_be_visible()
    assert state["selected"] == personal["connection_id"]
    assert count("personal/stage/start") == 0
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    state["personal_staging_available"] = True
    state["api_key_configuration_available"] = True
    with page.expect_response(re.compile(r"/api/ai/providers$")):
        page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
    role_pill.get_by_role("button", name="Open Primary model provider").click()
    # A transient inventory read failure freezes method choice but must not
    # strand the account sign-in user in a silent, disabled radio group.
    account_radio = dialog.get_by_role("radio", name="Account sign-in", exact=True)
    key_radio = dialog.get_by_role("radio", name="API key", exact=True)
    expect(account_radio).to_be_enabled()
    state["inventory_failure"] = True
    with page.expect_response(re.compile(r"/api/ai/providers$")):
        page.evaluate("window.dispatchEvent(new Event('sigma-provider-inventory-refresh'))")
    expect(
        dialog.get_by_text("Provider status could not be confirmed", exact=False)
    ).to_be_visible()
    expect(account_radio).to_be_disabled()
    expect(key_radio).to_be_disabled()
    before_selection = count("providers/select")
    state["inventory_failure"] = False
    with page.expect_response(re.compile(r"/api/ai/providers$")):
        dialog.get_by_role("button", name="Check provider status").click()
    expect(account_radio).to_be_enabled()
    expect(key_radio).to_be_enabled()
    assert count("providers/select") == before_selection
    # A terminal policy denial is visible, does not commit, and can be cancelled.
    state["personal_policy_denied"] = True
    state["personal_waiting"] = True
    dialog.get_by_role("button", name="Change account...", exact=True).click()
    expect(dialog.get_by_text("Authorizing account sign-in…", exact=True)).to_be_visible()
    account_radio = dialog.get_by_role("radio", name="Account sign-in", exact=True)
    key_radio = dialog.get_by_role("radio", name="API key", exact=True)
    cancel_signin = dialog.get_by_role("button", name="Cancel sign-in", exact=True)
    expect(account_radio).to_be_disabled()
    expect(key_radio).to_be_disabled()
    expect(dialog.get_by_role("button", name="Change account...", exact=True)).to_have_count(0)
    expect(cancel_signin).to_be_visible()
    account_box, key_box, cancel_box = (
        control.bounding_box() for control in (account_radio, key_radio, cancel_signin)
    )
    assert account_box and key_box and cancel_box
    assert account_box["y"] + account_box["height"] <= key_box["y"]
    assert key_box["y"] + key_box["height"] <= cancel_box["y"]
    state["personal_waiting"] = False
    expect(dialog.get_by_text(re.compile("organization does not allow"))).to_be_visible()
    expect(dialog.get_by_text("synthetic-provider-text-not-for-display")).to_have_count(0)
    expect(dialog.locator(".model-provider-billing")).to_have_count(0)
    assert count("personal/stage/commit-selection") == 0
    assert state["selected"] == personal["connection_id"]
    with page.expect_response(re.compile(r"/api/ai/personal/stage/cancel$")):
        dialog.get_by_role("button", name="Cancel sign-in", exact=True).click()
    expect(dialog.get_by_role("button", name="Change account...", exact=True)).to_be_enabled()
    state["personal_policy_denied"] = False
    dialog.get_by_role("button", name="Change account...", exact=True).click()
    expect(
        dialog.get_by_role("region", name="Connection summary").get_by_text(
            re.compile("staged-chatgpt@example.invalid")
        )
    ).to_be_visible()
    expect(dialog.get_by_role("button", name="Change account...", exact=True)).to_be_enabled()
    assert count("personal/stage/commit-selection") == 1
    assert state["selected"] == personal["connection_id"] and state["model_selection_enabled"]
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    assert count("personal/stage/cancel") == 1
    # Explicit None remains paused until an explicit account-method choice;
    # choosing the existing account activates it without a second control.
    role_pill.get_by_role("button", name="Open Primary model provider").click()
    provider.click()
    options.get_by_role("option", name="None", exact=True).click()
    expect(provider).to_have_attribute("data-value", "none")
    assert not state["model_selection_enabled"]
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    assert not state["model_selection_enabled"]
    role_pill.get_by_role("button", name="Open Primary model provider").click()
    provider.click()
    options.get_by_role("option", name="ChatGPT", exact=True).click()
    method = dialog.get_by_role("radiogroup", name="Connection method", exact=True)
    expect(method.get_by_role("radio", name="Account sign-in", exact=True)).not_to_be_checked()
    assert not state["model_selection_enabled"]
    account_radio = method.get_by_role("radio", name="Account sign-in", exact=True)
    account_radio.click()
    expect(account_radio).to_be_checked()
    expect(
        dialog.get_by_role("region", name="Connection summary").get_by_text(
            re.compile("staged-chatgpt@example.invalid")
        )
    ).to_be_visible()
    expect(dialog.get_by_role("button", name="Change account...", exact=True)).to_be_enabled()
    expect(dialog.get_by_role("button", name="Use selected connection", exact=True)).to_have_count(
        0
    )
    expect(
        dialog.get_by_text("Model access is paused until a verified provider is selected.")
    ).to_have_count(0)
    assert state["model_selection_enabled"] and state["selected"] == personal["connection_id"]
    assert count("personal/stage/commit-selection") == 1
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    # Hosted visibility is independent of the registered inventory. Preserve
    # the existing selected payer and expose only the supported choices.
    state["api_key_configuration_available"] = False
    state["hosted"] = True
    before_selection = state["selected"]
    page.reload()
    expect(role_pill).to_be_visible()
    role_pill.get_by_role("button", name="Open Primary model provider").click()
    expect(dialog).to_be_visible()
    provider.click()
    expect(options.get_by_role("option", name="Gemini", exact=True)).to_have_count(0)
    expect(options.get_by_role("option", name="ChatGPT", exact=True)).to_be_visible()
    assert options.get_by_role("option").all_text_contents() == ["None", "ChatGPT", "Sponsored"]
    page.keyboard.press("Escape")
    expect(dialog.get_by_text(re.compile("administrator setup|GEMINI_|GOOGLE_"))).to_have_count(0)
    assert state["selected"] == before_selection
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    state["hosted"] = False
    # Managed local capability is present but the first inventory read fails.
    # Check status must actually retry cloud status and inventory, keep the
    # dialog open, and never commit a draft against an unknown revision.
    state["inventory_failure"] = True
    state.update(mode="browse", model_selection_enabled=False)
    before_select = count("providers/select")
    page.reload()
    expect(startup_pill).to_have_text("No model provider")
    startup_pill.click()
    expect(
        dialog.get_by_text("Provider status could not be confirmed.", exact=False)
    ).to_be_visible()
    expect(provider).to_be_enabled()
    expect(provider).to_have_attribute("data-value", "none")
    provider.click()
    page.get_by_role("option", name="ChatGPT", exact=True).click()
    expect(provider).to_have_attribute("data-value", "chatgpt")
    expect(dialog.get_by_text("This choice is not saved", exact=False)).to_be_visible()
    with (
        page.expect_response(re.compile(r"/api/cloud-auth/status$")),
        page.expect_response(re.compile(r"/api/ai/providers$")),
    ):
        dialog.get_by_role("button", name="Check status").click()
    expect(dialog.get_by_text("Provider status is still unavailable.", exact=False)).to_be_visible()
    assert count("providers/select") == before_select
    state["inventory_failure"] = False
    with page.expect_response(re.compile(r"/api/ai/providers$")):
        dialog.get_by_role("button", name="Check status").click()
    expect(dialog).to_be_visible()
    expect(provider).to_have_attribute("data-value", "none")
    expect(provider).to_be_enabled()
    assert count("providers/select") == before_select
    assert state["model_selection_enabled"] is False
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    # Version 2 exposes only a noncredential capability while signed out.
    state["signed_out"] = True
    page.evaluate("sessionStorage.setItem('sigma.guestWelcomeDismissed', 'true')")
    before = count("providers")
    page.reload()
    signed_out_pill = page.get_by_role("combobox", name="Model provider", exact=True)
    expect(signed_out_pill).to_be_visible()
    signed_out_pill.click()
    expect(dialog).to_be_visible()
    expect(provider).to_have_attribute("data-value", "none")
    expect(provider).to_be_enabled()
    expect(dialog.get_by_role("link", name="Sign in with Google")).to_be_visible()
    provider.click()
    page.get_by_role("option", name="ChatGPT", exact=True).click()
    expect(provider).to_have_attribute("data-value", "chatgpt")
    expect(dialog.get_by_role("button", name="Use selected provider")).to_have_count(0)
    assert count("providers") == before
    dialog.get_by_role("button", name="Close model provider").click()
    expect(dialog).to_have_count(0)
    assert not errors, errors
    context.close()
    browser.close()

print("PASS provider UI mock acceptance; no provider calls.")
