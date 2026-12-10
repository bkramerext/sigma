"""Browser acceptance for local account-scoped collaboration against real APIs.

Two independent loopback mock-auth browser profiles exercise the production
workspace, ACL, revision and project persistence paths. No collaboration API
response is stubbed. Actual Google OAuth still requires manual smoke testing.
"""

from __future__ import annotations

import os
import secrets
import socket
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote
from urllib.request import urlopen
from uuid import uuid4

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OWNER = "mock-member-a@localhost.invalid"
COLLABORATOR = "mock-member-b@localhost.invalid"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for(url: str, process: subprocess.Popen, log: Path) -> None:
    for _ in range(100):
        if process.poll() is not None:
            raise AssertionError(f"Fixture exited: {log.read_text()[-3000:]}")
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (OSError, TimeoutError):
            time.sleep(0.2)
    raise AssertionError(f"Fixture never became ready: {log.read_text()[-3000:]}")


def get_json(response) -> dict:
    data = response.json()
    assert isinstance(data, dict), data
    return data


def choose_difficulty(dialog, name: str) -> None:
    dialog.get_by_role("combobox", name="Difficulty").click()
    dialog.get_by_role("option", name=name).click()


def expand_saved_group(page) -> None:
    # Saved categories retain their collapsed state across navigations.
    group = page.locator("#recent-panel details.recent-type-group").first
    expect(group).to_be_visible()
    # The sticky account header can cover the category summary when Chrome
    # auto-scrolls it to the top. Disclosure behavior has independent tests;
    # expose its contents here to exercise the actual shared-project shortcut.
    group.evaluate("element => { element.open = true; }")
    expect(group).to_have_attribute("open", "")


def exercise(ui: str, workspaces: Path) -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ.get(
                "SIGMA_BROWSER_EXECUTABLE",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            ),
            headless=True,
        )
        owner_context = browser.new_context(viewport={"width": 1440, "height": 930})
        member_context = browser.new_context(viewport={"width": 1440, "height": 930})

        for context, identity, email in (
            (owner_context, "member-a", OWNER),
            (member_context, "member-b", COLLABORATOR),
        ):
            login = context.request.post(
                ui + "/api/cloud-auth/mock/select?identity=" + identity,
                headers={"Origin": ui},
            )
            assert login.status == 204, login.text()
            status = context.request.get(ui + "/api/cloud-auth/status")
            assert status.status == 200, status.text()
            assert get_json(status)["user"]["email"] == email

        owner = owner_context.new_page()
        member = member_context.new_page()

        # User-wide security preference uses the real authenticated API and
        # existing User Settings auto-save, not Project Settings or localStorage.
        for page, expected in ((owner, False), (member, False)):
            page.goto(ui)
            page.get_by_role("button", name="Settings", exact=True).click()
            settings = page.get_by_role("dialog", name="User Settings")
            settings.get_by_role("tab", name="Preferences").click()
            inactivity = settings.get_by_role(
                "checkbox", name="Sign out after one hour of inactivity"
            )
            expect(inactivity).to_be_enabled()
            if expected:
                expect(inactivity).to_be_checked()
            else:
                expect(inactivity).not_to_be_checked()
            expect(inactivity).to_have_attribute("aria-describedby", "sigma-login-inactivity-help")
            expect(settings.locator("#sigma-login-inactivity-help")).to_contain_text(
                "Normally, you are signed out after 7 days of inactivity or 30 days after signing in"
            )
            if page is owner:
                inactivity.check()
                with page.expect_response(
                    lambda response: (
                        "/api/user-preferences/login-inactivity" in response.url
                        and response.request.method == "PUT"
                    )
                ) as saved:
                    settings.get_by_role("button", name="Close Settings").click()
                assert saved.value.ok, saved.value.text()
            else:
                settings.get_by_role("button", name="Close Settings").click()
            expect(settings).not_to_be_visible()

        owner.reload()
        owner.get_by_role("button", name="Settings", exact=True).click()
        settings = owner.get_by_role("dialog", name="User Settings")
        settings.get_by_role("tab", name="Preferences").click()
        expect(
            settings.get_by_role("checkbox", name="Sign out after one hour of inactivity")
        ).to_be_checked()
        settings.get_by_role("button", name="Close Settings").click()
        expect(settings).not_to_be_visible()
        assert get_json(owner_context.request.get(ui + "/api/user-preferences/login-inactivity"))[
            "enabled"
        ]
        assert not get_json(
            member_context.request.get(ui + "/api/user-preferences/login-inactivity")
        )["enabled"]

        title = "Local shared acceptance " + secrets.token_hex(4)
        created = owner_context.request.post(
            ui + "/api/projects/create",
            headers={"Origin": ui},
            data={
                "title": title,
                "problem": "Verify separate local accounts use one original project path.",
                "investigation_type": "mathematical",
            },
        )
        assert created.status == 201, created.text()
        project = get_json(created)
        path = project["path"]
        url = ui + "/project?path=" + quote(path, safe="")
        assert Path(path).is_dir() and (Path(path) / "project.json").is_file()

        # Member cannot see the owner's project before invitation.
        forbidden = member_context.request.get(ui + "/api/projects/inspect", params={"path": path})
        assert forbidden.status in {400, 401, 403, 404}, forbidden.text()
        before = get_json(member_context.request.get(ui + "/api/projects/recent"))
        assert all(item["path"] != path for item in before["projects"])

        owner.goto(url)
        owner.get_by_role("button", name="Project settings", exact=True).click()
        owner_dialog = owner.get_by_role("dialog", name="Project Settings")
        expect(owner_dialog.get_by_role("region", name="Collaborators")).to_be_visible()
        expect(owner_dialog.get_by_text(OWNER)).to_be_visible()
        expect(owner_dialog.locator(".sigma-project-location code")).to_have_text(path)
        expect(owner_dialog.get_by_role("button", name="Copy project location")).to_be_visible()
        assert owner_dialog.get_by_role("button", name=f"Remove {OWNER}").count() == 0
        # Project owner has real dropdowns, but neither displays hover text.
        for name in ("Research category", "Difficulty"):
            control = owner_dialog.get_by_role("combobox", name=name)
            expect(control).to_be_visible()
            expect(control).to_have_attribute("data-tooltip-disabled", "true")
            assert control.get_attribute("title") is None
        owner_dialog.get_by_role("button", name="Add collaborator").click()
        invite_input = owner_dialog.get_by_label("New collaborator email")
        invite_input.fill(COLLABORATOR)
        invite_input.press("Tab")
        expect(owner_dialog.get_by_text(COLLABORATOR)).to_be_visible()
        owner_dialog.get_by_role("button", name="Close Project Settings").click()
        expect(owner_dialog).not_to_be_visible()

        shared_response = owner_context.request.get(
            ui + "/api/projects/collaboration", params={"path": path}
        )
        assert shared_response.status == 200, shared_response.text()
        shared = get_json(shared_response)
        assert shared["owner"] == OWNER
        assert shared["collaborators"] == [COLLABORATOR]
        assert shared["revision"] >= 1

        permitted = member_context.request.get(ui + "/api/projects/inspect", params={"path": path})
        assert permitted.status == 200, permitted.text()
        assert get_json(permitted)["path"] == path
        recent = get_json(member_context.request.get(ui + "/api/projects/recent"))
        assert any(row["path"] == path and row["shared"] for row in recent["projects"])
        status = get_json(member_context.request.get(ui + "/api/cloud-auth/status"))
        member_root = workspaces / status["account"]["workspace"]["id"]
        assert not (member_root / Path(path).name).exists(), "No collaborator project copy"

        # N's own Saved tab must show the owner's project and group icon.
        member.goto(ui)
        member.get_by_role("tab", name="My Work").click()
        expand_saved_group(member)
        expect(
            member.get_by_role("button", name=f"Manage collaborators for {title}")
        ).to_be_visible()

        # The Users Round shortcut opens the owner's original project in Settings.
        owner.goto(ui)
        owner.get_by_role("tab", name="My Work").click()
        expand_saved_group(owner)
        shortcut = owner.get_by_role("button", name=f"Manage collaborators for {title}")
        expect(shortcut).to_be_visible()
        # Trigger the actual button handler without a sticky-header hit-test
        # race; the separate layout suite covers pointer positioning.
        shortcut.evaluate("element => element.click()")
        owner_dialog = owner.get_by_role("dialog", name="Project Settings")
        expect(owner_dialog).to_be_visible()
        # Home Group must arrive with the collaboration snapshot already
        # loaded, not issue a second Settings request after opening the dialog.
        expect(owner_dialog.get_by_text("Loading shared settings…", exact=True)).to_have_count(0)
        expect(owner_dialog.get_by_role("region", name="Collaborators")).to_be_visible()
        # Shared-project settings is a one-shot deep link, not persistent on refresh.
        assert owner.evaluate("new URL(location.href).searchParams.get('settings')") is None

        # An email deep link opens immediately only for the invited account.
        invitation_url = (
            url
            + "&invited_email="
            + quote(COLLABORATOR, safe="")
            + "&project_title="
            + quote(title, safe="")
        )
        member.goto(invitation_url)
        expect(member.get_by_role("button", name="Project settings", exact=True)).to_be_visible()
        expect(member.get_by_role("dialog", name="Open shared project")).to_have_count(0)

        # A different signed-in account is guided Home instead of getting
        # the raw Project unavailable/access-denied error.
        wrong_account = owner_context.new_page()
        wrong_account.goto(invitation_url)
        expect(wrong_account).to_have_url(ui + "/")
        welcome = wrong_account.get_by_role("dialog", name="Open shared project")
        expect(welcome).to_be_visible()
        expect(welcome.get_by_text(COLLABORATOR)).to_be_visible()
        expect(welcome.get_by_text(title, exact=True)).to_be_visible()
        expect(welcome.get_by_role("link", name="Sign in with Google")).to_have_attribute(
            "href", "/api/cloud-auth/login"
        )
        expect(wrong_account.get_by_text("Project unavailable")).to_have_count(0)
        welcome.get_by_role("button", name="Not now").click()
        expect(welcome).not_to_be_visible()
        wrong_account.close()

        # A signed-out visitor should see the same welcome, with an existing
        # sign-in/invitation route, before any project API request is made.
        guest_context = browser.new_context(viewport={"width": 1440, "height": 930})
        guest = guest_context.new_page()
        guest.goto(invitation_url)
        expect(guest).to_have_url(ui + "/")
        guest_welcome = guest.get_by_role("dialog", name="Open shared project")
        expect(guest_welcome).to_be_visible()
        expect(guest_welcome.get_by_text(COLLABORATOR)).to_be_visible()
        expect(guest_welcome.get_by_role("link", name="Sign in with Google")).to_be_visible()
        expect(guest_welcome.get_by_text("Request invitation")).to_have_count(0)

        # Simulate successful Google sign-in to the invited account without
        # leaving this browser context: its pending link should reopen itself.
        selected = guest_context.request.post(
            ui + "/api/cloud-auth/mock/select?identity=member-b",
            headers={
                "Origin": ui,
                "X-Sigma-Window": guest.evaluate("sessionStorage.getItem('sigma.auth.window')"),
            },
        )
        assert selected.status == 204, selected.text()
        guest.reload()
        expect(guest).to_have_url(url)
        expect(guest.get_by_role("button", name="Project settings", exact=True)).to_be_visible()
        guest_context.close()

        # Collaborators may edit the research description, but the owner
        # alone can change the project title.
        member.goto(url)
        expect(member.get_by_role("button", name="Edit project fields")).to_be_visible()
        member.get_by_role("button", name="Edit project fields").click()
        assert member.get_by_role("textbox", name="Project title").count() == 0
        expect(member.locator(".sigma-description-title-row .current-project")).to_have_text(title)
        expect(member.get_by_role("textbox", name="Research Problem")).to_be_visible()
        member.get_by_role("button", name="Cancel", exact=True).click()

        # Non-owners see values in the established field layout, not disabled
        # dropdowns that could be activated with a pointer or keyboard.
        member.goto(url)
        member.get_by_role("button", name="Project settings", exact=True).click()
        member_dialog = member.get_by_role("dialog", name="Project Settings")
        expect(member_dialog.get_by_role("region", name="Collaborators")).to_be_visible()
        expect(member_dialog.locator(".sigma-project-location")).to_have_count(0)
        expect(member_dialog.get_by_role("button", name="Copy project location")).to_have_count(0)
        assert member_dialog.get_by_role("combobox", name="Research category").count() == 0
        assert member_dialog.get_by_role("combobox", name="Difficulty").count() == 0
        readonly = member_dialog.locator(
            ".settings-classification-row .sigma-classification-readonly"
        )
        assert readonly.count() == 2
        expect(readonly.nth(0)).to_contain_text("Mathematics")
        expect(readonly.nth(1)).to_have_text("Medium")
        assert (
            member_dialog.locator(".settings-classification-row .research-type-chevron").count()
            == 0
        )
        expect(member_dialog.locator(".project-classification-readonly-note")).to_have_text(
            "Title, research category, difficulty, and user settings are inherited from the project owner."
        )
        # Pointer clicks and keyboard actions cannot open a listbox.
        readonly.nth(0).click()
        readonly.nth(1).click()
        member_dialog.press("ArrowDown")
        assert member_dialog.get_by_role("listbox", name="Research category").count() == 0
        assert member_dialog.get_by_role("listbox", name="Difficulty").count() == 0
        member_dialog.get_by_role("button", name="Close Project Settings").click()
        expect(member_dialog).not_to_be_visible()

        # A title saved by the owner must propagate to N's already-open window,
        # even when that browser tab is backgrounded.
        member.evaluate(
            """() => Object.defineProperty(document, 'visibilityState',
                {configurable: true, get: () => 'hidden'})"""
        )
        owner_dialog.get_by_role("button", name="Close Project Settings").click()
        owner.get_by_role("button", name="Edit project fields").click()
        # Editing keeps other Project actions visible but unmistakably gray.
        for action in (
            "Research Q/A",
            "Lean proof verification",
            "Export project",
            "Email project",
            "Project settings",
        ):
            button = owner.get_by_role("button", name=action, exact=True)
            expect(button).to_be_disabled()
            expect(button).to_have_css("opacity", "0.38")
        title = title + " renamed"
        owner.get_by_role("textbox", name="Project title").fill(title)
        owner.get_by_role("button", name="Save", exact=True).click()
        expect(owner.locator(".project-overview-card .current-project")).to_have_text(title)
        expect(member.locator(".project-overview-card .current-project")).to_have_text(
            title, timeout=20000
        )

        # The same authorization is enforced at the API boundary. Forged
        # classification requests must never change the stored project.
        from_view = get_json(
            member_context.request.get(ui + "/api/projects/inspect", params={"path": path})
        )
        initial_settings = {
            key: from_view["project"][key]
            for key in (
                "title",
                "problem",
                "desired_outcomes",
                "paper_requirements",
                "investigation_type",
                "ai_model",
                "reasoning_effort",
                "difficulty",
                "show_advanced_outcome_details",
            )
        }
        member_collaboration = get_json(
            member_context.request.get(ui + "/api/projects/collaboration", params={"path": path})
        )
        for field, forbidden_value in (
            ("investigation_type", "physics"),
            ("difficulty", "hard"),
            ("title", title + " unauthorized"),
        ):
            attempt = member_context.request.post(
                ui + "/api/projects/update",
                headers={"Origin": ui},
                data={
                    **initial_settings,
                    field: forbidden_value,
                    "path": path,
                    "expected": initial_settings,
                    "expected_revision": member_collaboration["revision"],
                    "collaborators": member_collaboration["collaborators"],
                },
            )
            assert attempt.status >= 400, (field, attempt.status, attempt.text())
            assert "Only the project owner" in attempt.text(), (field, attempt.text())
            still = get_json(
                owner_context.request.get(ui + "/api/projects/inspect", params={"path": path})
            )
            assert still["project"][field] == initial_settings[field], field

        # A non-owner can still edit the research subject. Keep Z's Settings
        # open: a remote save must update its contents without dismissing it.
        owner.get_by_role("button", name="Project settings", exact=True).click()
        owner_dialog = owner.get_by_role("dialog", name="Project Settings")
        expect(owner_dialog).to_be_visible()
        amended = "Research subject updated by collaborator"
        subject_update = member_context.request.post(
            ui + "/api/projects/update",
            headers={"Origin": ui},
            data={
                **initial_settings,
                "problem": amended,
                "path": path,
                "expected": initial_settings,
                "expected_revision": member_collaboration["revision"],
                "collaborators": member_collaboration["collaborators"],
            },
        )
        assert subject_update.status == 200, subject_update.text()
        updated = get_json(
            owner_context.request.get(ui + "/api/projects/inspect", params={"path": path})
        )
        assert updated["project"]["problem"] == amended, updated
        assert updated["project"]["difficulty"] == "medium", updated
        # Exercise the same open browser pair for another saved field update.
        expect(owner.locator(".project-overview-card")).to_contain_text(amended, timeout=20000)

        # Project Settings is a live view in both windows, not a stale editor
        # that is forcibly dismissed on every shared revision.
        expect(owner_dialog).to_be_visible(timeout=20000)
        expect(owner_dialog.get_by_role("combobox", name="Difficulty")).to_have_text("Medium")
        member.get_by_role("button", name="Project settings", exact=True).click()
        member_dialog = member.get_by_role("dialog", name="Project Settings")
        expect(member_dialog).to_be_visible()
        expect(member_dialog.locator(".settings-classification-row")).to_contain_text("Medium")
        # A previous revision's refresh can already be in flight. Require
        # the new value in the remote browser and authoritative storage below,
        # rather than assuming the first open response belongs to this save.
        choose_difficulty(owner_dialog, "Hard")
        expect(owner_dialog).to_be_visible()
        expect(member_dialog).to_be_visible()
        expect(member_dialog.locator(".settings-classification-row")).to_contain_text(
            "Hard", timeout=20000
        )
        updated = get_json(
            owner_context.request.get(ui + "/api/projects/inspect", params={"path": path})
        )
        assert updated["project"]["difficulty"] == "hard", updated

        # Category and collaborator changes must also appear in N's open dialog.
        category = owner_dialog.get_by_role("combobox", name="Research category")
        category.click()
        owner_dialog.get_by_role("option", name="Physics", exact=True).click()
        expect(member_dialog.locator(".settings-classification-row")).to_contain_text(
            "Physics", timeout=20000
        )
        expect(member_dialog).to_be_visible()
        category.click()
        owner_dialog.get_by_role("option", name="Mathematics", exact=True).click()
        expect(member_dialog.locator(".settings-classification-row")).to_contain_text(
            "Mathematics", timeout=20000
        )
        owner_dialog.get_by_role("button", name="Add collaborator").click()
        invite = owner_dialog.get_by_label("New collaborator email")
        invite.fill("third@example.org")
        invite.press("Tab")
        expect(owner_dialog.get_by_text("third@example.org")).to_be_visible()
        # Establish the owner's debounced collaboration write committed,
        # then test N's already-open dialog update. This distinguishes a
        # discarded draft from an unsynchronized remote collaborator list.
        saved_members: list[str] = []
        for _attempt in range(100):
            owner_state = get_json(
                owner_context.request.get(ui + "/api/projects/collaboration", params={"path": path})
            )
            saved_members = owner_state["collaborators"]
            if "third@example.org" in saved_members:
                break
            time.sleep(0.2)
        assert "third@example.org" in saved_members, (
            "Owner's staged collaborator was lost before persistence",
            saved_members,
        )
        expect(member_dialog.get_by_text("third@example.org")).to_be_visible(timeout=20000)
        expect(member_dialog).to_be_visible()
        # Remove the temporary guest so later revoke-last-member coverage still
        # observes the project becoming private (no shared shortcut in My Work).
        owner_dialog.get_by_role("button", name="Remove third@example.org").click()
        expect(member_dialog.get_by_text("third@example.org")).to_have_count(0, timeout=20000)
        expect(member_dialog).to_be_visible()

        owner_dialog.get_by_role("button", name="Close Project Settings").click()
        member_dialog.get_by_role("button", name="Close Project Settings").click()
        expect(owner_dialog).not_to_be_visible()
        expect(member_dialog).not_to_be_visible()

        # Reuse the SAME N/Z browser profiles to test the entire shared Session
        # admission/control path against real auth, ACL and SQLite persistence.
        # Mock execution is provider-free but now follows real queue semantics.
        project_id = get_json(
            owner_context.request.get(ui + "/api/projects/inspect", params={"path": path})
        )["project"]["id"]
        strategy_response = get_json(
            owner_context.request.get(ui + "/api/projects/strategies", params={"path": path})
        )["strategies"]
        if strategy_response:
            strategy_id = strategy_response[0]["id"]
        else:
            made = owner_context.request.post(
                ui + "/api/projects/strategies",
                headers={"Origin": ui},
                data={
                    "path": path,
                    "title": "Concurrent collaborator research",
                    "approach": "Test independent ownership and queued capacity.",
                },
            )
            assert made.status == 201, made.text()
            strategy_id = get_json(
                owner_context.request.get(ui + "/api/projects/strategies", params={"path": path})
            )["strategies"][0]["id"]

        # Seed a link before execution admission. A selected source may
        # subsequently fail acquisition; editing its selection must not
        # require a live fetch or the execution lease.
        toggle_url = "https://example.org/selection-fixture-743"
        seeded_source = owner_context.request.post(
            ui + "/api/projects/evidence/link",
            headers={"Origin": ui},
            data={"path": path, "url": toggle_url},
        )
        assert seeded_source.status == 200, seeded_source.text()
        toggle_id = get_json(seeded_source)["id"]

        def submit_mock(context):
            return context.request.post(
                ui + "/api/projects/research-sessions/mock",
                headers={"Origin": ui},
                data={
                    "path": path,
                    "expected_project_id": project_id,
                    "strategy_id": strategy_id,
                    "idempotency_key": str(uuid4()),
                },
            )

        armed = owner_context.request.post(
            ui + "/api/__fixture/collaboration-arm-freeze-sessions",
            headers={"Origin": ui},
            data={"path": path},
        )
        assert armed.status == 200, armed.text()
        first_response = submit_mock(owner_context)
        second_response = submit_mock(member_context)
        assert first_response.status == 200, first_response.text()
        assert second_response.status == 200, second_response.text()
        first_run = get_json(first_response)
        second_run = get_json(second_response)
        assert first_run["id"] != second_run["id"]
        assert second_run["session_number"] == first_run["session_number"] + 1
        assert first_run["created_by"] == OWNER
        assert second_run["created_by"] == COLLABORATOR

        # Both mocks are initially queued. Explicitly advance the first run
        # once before freezing; otherwise this test races the browser's
        # background polling and can find no running run at all. The armed
        # stage-1 guard holds a running mock, so the probe cannot finish it.
        primed = owner_context.request.get(
            ui + "/api/projects/research-sessions", params={"path": path}
        )
        assert primed.status == 200, primed.text()
        assert any(run["status"] == "running" for run in get_json(primed)["sessions"]), (
            "Fixture failed to promote one queued mock before freezing"
        )
        held = owner_context.request.post(
            ui + "/api/__fixture/collaboration-freeze-sessions",
            headers={"Origin": ui},
            data={"path": path},
        )
        assert held.status == 200, held.text()
        # One project running slot: either creator may win; the other waits.
        # Do not impose deterministic ordering on legitimately concurrent jobs.
        status = get_json(
            owner_context.request.get(ui + "/api/projects/research-sessions", params={"path": path})
        )
        statuses = {item["id"]: item["status"] for item in status["sessions"]}
        assert {statuses[first_run["id"]], statuses[second_run["id"]]} == {
            "running",
            "queued",
        }, statuses

        # The same authenticated N/Z project windows must display every live
        # Session on its own tooltip line, with creator and queued/running state.
        for page in (owner, member):
            page.goto(url)
            page.wait_for_function(
                """({first, second, owner, member, firstStatus, secondStatus}) => {
                    const tip = document.querySelector('.project-header-title-action .research-running-indicator-frame')
                        ?.getAttribute('data-tooltip') || '';
                    const lines = tip.split('\\n').filter(Boolean);
                    return lines.length === 2
                        && lines.every(line => !line.includes('(running)'))
                        && lines.some(line => line.includes('Session ' + first)
                            && line.includes(owner) && line.includes(firstStatus))
                        && lines.some(line => line.includes('Session ' + second)
                            && line.includes(member) && line.includes(secondStatus));
                }""",
                arg={
                    "first": first_run["session_number"],
                    "second": second_run["session_number"],
                    "firstStatus": "" if statuses[first_run["id"]] == "running" else "(queued)",
                    "secondStatus": "" if statuses[second_run["id"]] == "running" else "(queued)",
                    "owner": OWNER,
                    "member": COLLABORATOR,
                },
                timeout=20000,
            )

        # A running/queued session must not lock the human out of the
        # project-level selection. Exercise the actual buttons and file
        # chooser with real HTTP, ACL and persistence.
        for page in (owner, member):
            project_toggle = page.get_by_role("button", name="Project", exact=True).first
            if project_toggle.get_attribute("aria-expanded") == "false":
                project_toggle.click()
            source_toggle = page.get_by_role("button", name="Source Material", exact=True)
            if source_toggle.get_attribute("aria-expanded") == "false":
                source_toggle.click()
        source_row = member.locator(".sigma-evidence-row").filter(
            has=member.locator(f'a[href="{toggle_url}"]')
        )
        with member.expect_response(
            lambda response: (
                response.url.endswith(f"/evidence/{toggle_id}/enabled")
                and response.request.method == "PATCH"
            )
        ) as toggled:
            source_row.get_by_role("button", name=f"Disable {toggle_url}").click()
        assert toggled.value.ok, toggled.value.text()
        expect(source_row.get_by_role("button", name=f"Enable {toggle_url}")).to_be_visible()
        member.reload()
        expect(member.get_by_role("button", name=f"Enable {toggle_url}")).to_be_visible()
        source_rows = get_json(
            owner_context.request.get(ui + "/api/projects/evidence", params={"path": path})
        )["files"]
        assert next(row for row in source_rows if row["id"] == toggle_id)["enabled"] is False
        member.get_by_role("button", name=f"Enable {toggle_url}").click()
        expect(member.get_by_role("button", name=f"Disable {toggle_url}")).to_be_visible()
        # Leave this synthetic link disabled; no retrieval is requested.
        member.get_by_role("button", name=f"Disable {toggle_url}").click()
        expect(member.get_by_role("button", name=f"Enable {toggle_url}")).to_be_visible()

        pdf_fixture = ROOT / "tests/fixtures/sigma-valid-sample-paper.pdf"
        with member.expect_file_chooser() as chooser:
            member.get_by_role("button", name="Attach a file").click()
        with member.expect_response(
            lambda response: (
                "/api/projects/evidence?" in response.url and response.request.method == "POST"
            )
        ) as attachment:
            chooser.value.set_files(pdf_fixture)
        assert attachment.value.ok, attachment.value.text()
        # Chromium can evict a browser response body after the collaboration
        # refresh. Assert the actual upload status, UI and persisted record.
        uploaded_name = pdf_fixture.name
        expect(member.get_by_role("button", name=f"Disable {uploaded_name}")).to_be_visible()
        uploaded_rows = get_json(
            owner_context.request.get(ui + "/api/projects/evidence", params={"path": path})
        )["files"]
        uploaded_source = next(row for row in uploaded_rows if row.get("filename") == uploaded_name)
        assert uploaded_source["enabled"] is True
        member.get_by_role("button", name=f"Disable {uploaded_name}").click()
        expect(member.get_by_role("button", name=f"Enable {uploaded_name}")).to_be_visible()
        member.reload()
        expect(member.get_by_role("button", name=f"Enable {uploaded_name}")).to_be_visible()
        member.get_by_role("button", name=f"Enable {uploaded_name}").click()
        expect(member.get_by_role("button", name=f"Disable {uploaded_name}")).to_be_visible()
        with member.expect_file_chooser() as invalid_chooser:
            member.get_by_role("button", name="Attach a file").click()
        with member.expect_response(
            lambda response: (
                "/api/projects/evidence?" in response.url and response.request.method == "POST"
            )
        ) as invalid:
            invalid_chooser.value.set_files(
                {"name": "invalid.pdf", "mimeType": "application/pdf", "buffer": b"not a PDF"}
            )
        assert invalid.value.status == 400, invalid.value.text()
        expect(member.locator(".sigma-supplied-evidence").get_by_role("alert")).to_contain_text(
            "Expected a valid PDF"
        )
        persisted = get_json(
            owner_context.request.get(ui + "/api/projects/evidence", params={"path": path})
        )["files"]
        assert {row["id"] for row in persisted} == {toggle_id, uploaded_source["id"]}
        assert next(row for row in persisted if row["id"] == uploaded_source["id"])["enabled"]
        print("PASS active-run Source Material toggle, PDF chooser, reload and invalid upload")

        # Ask twice from different authenticated accounts while the two Session
        # runs remain active/queued. Hold fake provider calls (not the API or
        # storage) so both browser contexts must see four distinct activities.
        qa_questions = (
            "What research evidence can the owner corroborate?",
            "Which skeptic objections can the collaborator assess?",
        )
        request_ids = (uuid4().hex, uuid4().hex)
        # The public mock walkthrough route must keep refusing potential
        # provider calls. Only the import-guarded deterministic fixture alias
        # can exercise the actual Q/A handler in this acceptance run.
        prohibited = owner_context.request.post(
            ui + "/api/projects/research-qa",
            headers={"Origin": ui},
            data={
                "path": path,
                "expected_project_id": project_id,
                "expected_binding": "fixture:collaboration-qa",
                "question": qa_questions[0],
                "request_id": uuid4().hex,
            },
        )
        assert prohibited.status == 403, prohibited.text()
        assert get_json(prohibited).get("simulated") is True
        submit_qa = """({path, projectId, question, requestId}) => {
            window.sigmaCollaborationQA = fetch('/api/__fixture/collaboration-qa-ask', {
                method: 'POST', headers: {'Content-Type':'application/json'},
                body: JSON.stringify({
                    path, expected_project_id: projectId,
                    expected_binding: 'fixture:collaboration-qa',
                    question, request_id: requestId
                })
            }).then(async response => ({status: response.status, data: await response.json()}))
              .catch(error => ({status: 0, error: String(error)}));
        }"""
        for page, question, request_id in zip(
            (owner, member), qa_questions, request_ids, strict=True
        ):
            page.evaluate(
                submit_qa,
                {
                    "path": path,
                    "projectId": project_id,
                    "question": question,
                    "requestId": request_id,
                },
            )
        for _ in range(100):
            state = get_json(
                owner_context.request.get(ui + "/api/__fixture/collaboration-qa-state")
            )
            if state["started"] == 2:
                break
            time.sleep(0.1)
        else:
            # An early HTTP admission failure must be distinguished from a
            # provider-overlap timeout; surface actual browser responses.
            outcomes = [
                page.evaluate(
                    """async () => Promise.race([
                      window.sigmaCollaborationQA,
                      new Promise(resolve => setTimeout(() => resolve({pending: true}), 1000))
                    ])"""
                )
                for page in (owner, member)
            ]
            raise AssertionError(
                f"Both provider-free Q/A calls did not start: {state}; HTTP outcomes={outcomes}"
            )
        assert set(state["questions"]) == set(qa_questions), state

        # Same live activity endpoint under each identity, no faked UI response.
        for account, page in ((owner_context, owner), (member_context, member)):
            activity = account.request.get(
                ui + "/api/projects/activity-runs", params={"path": path}
            )
            assert activity.status == 200, activity.text()
            runs = get_json(activity)["runs"]
            assert len(runs) == 4, runs
            sessions = [run for run in runs if run["kind"] == "session"]
            answers = [run for run in runs if run["kind"] == "answer"]
            assert len(sessions) == len(answers) == 2, runs
            assert {run["creator"] for run in answers} == {OWNER, COLLABORATOR}, runs
            assert {run["status"] for run in sessions} == {"active", "queued"}, runs
            page.wait_for_function(
                """({owner, member}) => {
                    const tip = document.querySelector('.project-header-title-action .research-running-indicator-frame')
                        ?.getAttribute('data-tooltip') || '';
                    const lines = tip.split('\\n').filter(Boolean);
                    return lines.length === 4
                        && lines.filter(line => line.startsWith('Session ')).length === 2
                        && lines.filter(line => line.startsWith('Answer ')).length === 2
                        && lines.every(line => !line.includes('(running)'))
                        && lines.some(line => line.includes('(queued)'))
                        && lines.filter(line => line.includes(owner)).length === 2
                        && lines.filter(line => line.includes(member)).length === 2;
                }""",
                arg={"owner": OWNER, "member": COLLABORATOR},
                timeout=20000,
            )

        # A collaborator cannot piggyback on another creator's in-flight paid
        # request by reusing its request ID. Neither fixture call is duplicated.
        stolen = member_context.request.post(
            ui + "/api/__fixture/collaboration-qa-ask",
            headers={"Origin": ui},
            data={
                "path": path,
                "expected_project_id": project_id,
                "expected_binding": "fixture:collaboration-qa",
                "question": qa_questions[0],
                "request_id": request_ids[0],
            },
        )
        assert stolen.status >= 400, (stolen.status, stolen.text())
        assert (
            get_json(owner_context.request.get(ui + "/api/__fixture/collaboration-qa-state"))[
                "started"
            ]
            == 2
        )

        # Combine the two live Sessions and two held Q/A requests with two
        # independently admitted Papers. The real Paper gate serializes one
        # active generator and one queued generator; no provider is called.
        paper_runs = []
        for account in (owner_context, member_context):
            paper_response = account.request.post(
                ui + "/api/__fixture/collaboration-paper-start",
                headers={"Origin": ui},
                data={"path": path},
            )
            assert paper_response.status == 200, paper_response.text()
            paper_runs.append(get_json(paper_response))
        assert paper_runs[0]["run_id"] != paper_runs[1]["run_id"]
        assert paper_runs[1]["number"] == paper_runs[0]["number"] + 1
        # Cross-creator cancellation is forbidden even while queued. An
        # unauthorized release must leave both reservations and tasks intact.
        stolen_release = member_context.request.post(
            ui + "/api/__fixture/collaboration-paper-release",
            headers={"Origin": ui},
            data={"path": path, "run_id": paper_runs[0]["run_id"]},
        )
        assert stolen_release.status >= 400, stolen_release.text()

        for account, page in ((owner_context, owner), (member_context, member)):
            for _ in range(100):
                response = account.request.get(
                    ui + "/api/projects/activity-runs", params={"path": path}
                )
                assert response.status == 200, response.text()
                mixed = get_json(response)["runs"]
                paper_activity = [row for row in mixed if row["kind"] == "paper"]
                if len(mixed) == 6 and {row["status"] for row in paper_activity} == {
                    "active",
                    "queued",
                }:
                    break
                time.sleep(0.1)
            else:
                raise AssertionError(f"Expected six mixed activity rows: {mixed}")
            assert {row["creator"] for row in paper_activity} == {OWNER, COLLABORATOR}, mixed
            assert {row["number"] for row in paper_activity} == {
                item["number"] for item in paper_runs
            }, mixed
            page.wait_for_function(
                """({owner, member}) => {
                    const tip = document.querySelector('.project-header-title-action .research-running-indicator-frame')
                        ?.getAttribute('data-tooltip') || '';
                    const lines = tip.split('\\n').filter(Boolean);
                    return lines.length === 6
                        && lines.filter(line => line.startsWith('Session ')).length === 2
                        && lines.filter(line => line.startsWith('Paper ')).length === 2
                        && lines.filter(line => line.startsWith('Answer ')).length === 2
                        && lines.every(line => !line.includes('(running)'))
                        && lines.some(line => line.includes('(queued)'))
                        && lines.filter(line => line.includes(owner)).length === 3
                        && lines.filter(line => line.includes(member)).length === 3;
                }""",
                arg={"owner": OWNER, "member": COLLABORATOR},
                timeout=20000,
            )

        # Home's own green indicator lists all six independently attributed runs. A second tab
        # keeps both in-flight Q/A fetches attached to their original pages.
        homes = []
        for account in (owner_context, member_context):
            home = account.new_page()
            home.goto(ui)
            home.get_by_role("tab", name="My Work").click()
            expand_saved_group(home)
            indicator = home.get_by_role("button", name=f"Open active work in {title}")
            expect(indicator).to_be_visible(timeout=20000)
            home.wait_for_function(
                """({title, owner, member}) => {
                    const project = title;
                    const indicator = [...document.querySelectorAll(
                        'button.recent-activity-jump'
                    )].find(button => button.getAttribute('aria-label')
                        === 'Open active work in ' + project);
                    const lines = (indicator?.getAttribute('data-tooltip') || '').split('\\n')
                        .filter(Boolean);
                    return lines.every(line => !line.includes('(running)'))
                        && lines.some(line => line.includes('(queued)'))
                        && lines.length === 6
                        && lines.filter(line => line.startsWith('Session ')).length === 2
                        && lines.filter(line => line.startsWith('Paper ')).length === 2
                        && lines.filter(line => line.startsWith('Answer ')).length === 2
                        && lines.filter(line => line.includes(owner)).length === 3
                        && lines.filter(line => line.includes(member)).length === 3;
                }""",
                arg={"title": title, "owner": OWNER, "member": COLLABORATOR},
                timeout=20000,
            )
            homes.append(home)

        released = owner_context.request.post(
            ui + "/api/__fixture/collaboration-qa-release", headers={"Origin": ui}
        )
        assert released.status == 200, released.text()
        answers = []
        for page in (owner, member):
            outcome = page.evaluate("() => window.sigmaCollaborationQA")
            assert outcome["status"] == 200, outcome
            answers.append(outcome["data"])
        assert answers[0]["qa_id"] != answers[1]["qa_id"], answers
        assert answers[0]["created_by"] == OWNER, answers
        assert answers[1]["created_by"] == COLLABORATOR, answers
        all_answers = get_json(
            member_context.request.get(ui + "/api/projects/research-qa", params={"path": path})
        )["answers"]
        assert {record["created_by"] for record in all_answers} >= {OWNER, COLLABORATOR}
        assert {record["qa_id"] for record in all_answers} >= {
            answer["qa_id"] for answer in answers
        }
        # Creator/model attribution is inline metadata, not a smaller caption.
        # Exercise real Q/A cards under both independently authenticated users.
        for page in (owner, member):
            page.get_by_role("button", name="Research Q/A", exact=True).click()
            qa_dialog = page.get_by_role("dialog", name="Research Q/A")
            metadata = qa_dialog.locator(
                ".research-qa-library .saved-paper-meta .artifact-attribution"
            ).first
            expect(metadata).to_be_visible(timeout=20000)
            font_sizes = metadata.evaluate(
                """element => {
                    const current = Number.parseFloat(getComputedStyle(element).fontSize);
                    const parent = Number.parseFloat(
                        getComputedStyle(element.parentElement).fontSize
                    );
                    return [current, parent];
                }"""
            )
            assert font_sizes[0] == font_sizes[1], (
                "Q/A attribution must use the surrounding metadata font size",
                font_sizes,
            )
            qa_dialog.get_by_role("button", name="Close research Q/A").click()
        assert (
            get_json(owner_context.request.get(ui + "/api/__fixture/collaboration-qa-state"))[
                "started"
            ]
            == 2
        ), "No implicit provider retry is permitted"
        foreign_delete = member_context.request.delete(
            ui + f"/api/__fixture/collaboration-qa/{answers[0]['qa_id']}",
            params={"path": path},
            headers={"Origin": ui},
        )
        assert foreign_delete.status >= 400, foreign_delete.text()
        for account, paper in zip((owner_context, member_context), paper_runs, strict=True):
            released_paper = account.request.post(
                ui + "/api/__fixture/collaboration-paper-release",
                headers={"Origin": ui},
                data={"path": path, "run_id": paper["run_id"]},
            )
            assert released_paper.status == 200, released_paper.text()
        # Real-Chrome regression: removing a stopped paper is independent of
        # another active paper, including confirmation hit testing and API.
        active_delete_fixture = owner_context.request.post(
            ui + "/api/__fixture/collaboration-paper-start",
            headers={"Origin": ui},
            data={"path": path},
        )
        assert active_delete_fixture.status == 200, active_delete_fixture.text()
        active_run = get_json(active_delete_fixture)
        owner.goto(url)
        disclosure = owner.get_by_role("button", name="Papers", exact=True)
        if disclosure.get_attribute("aria-expanded") == "false":
            disclosure.click()
        expect(
            owner.get_by_role("button", name=f"Stop Paper {active_run['number']}")
        ).to_be_visible(timeout=20000)
        # Keep the active run selected. The later stopped run must remain a
        # separately controlled card, despite the shared project's polling.
        stopped_delete_fixture = owner_context.request.post(
            ui + "/api/__fixture/collaboration-paper-stopped",
            headers={"Origin": ui},
            data={"path": path},
        )
        assert stopped_delete_fixture.status == 200, stopped_delete_fixture.text()
        stopped_run = get_json(stopped_delete_fixture)
        second_delete_fixture = owner_context.request.post(
            ui + "/api/__fixture/collaboration-paper-stopped",
            headers={"Origin": ui},
            data={"path": path},
        )
        assert second_delete_fixture.status == 200, second_delete_fixture.text()
        next_stopped_run = get_json(second_delete_fixture)
        # Delay only the first browser request, not the backend, to verify
        # pending protection and a second removal before the first finishes.
        owner.evaluate(
            """firstId => {
              const original = window.fetch.bind(window);
              window.fetch = (input, init) => {
                const target = typeof input === 'string' ? input : input.url;
                if (target.includes('/api/projects/papers/discard')
                    && init?.body?.includes(firstId)) {
                  return new Promise((resolve, reject) =>
                    setTimeout(() => original(input, init).then(resolve, reject), 2500));
                }
                return original(input, init);
              };
            }""",
            stopped_run["run_id"],
        )
        remove = owner.get_by_role(
            "button", name=f"Remove unfinished Paper {stopped_run['number']}"
        )
        expect(remove).to_be_visible(timeout=20000)
        remove.click()
        confirmation = owner.get_by_role(
            "dialog", name=f"Confirm removing unfinished paper {stopped_run['number']}"
        )
        expect(confirmation).to_be_visible()
        confirm = confirmation.get_by_role("button", name="Confirm", exact=True)
        expect(confirm).to_be_enabled()
        confirm.click()
        expect(confirmation).not_to_be_visible(timeout=500)
        first_row = owner.locator(f'[data-paper-run="{stopped_run["run_id"]}"]')
        expect(first_row).to_have_attribute("data-removal-pending", "true", timeout=500)
        expect(first_row).not_to_have_attribute("data-removal-phase", "exiting")
        # The second confirmation must open and complete without waiting for
        # the previous delayed request; no project-wide removal-busy flag.
        remove_second = owner.get_by_role(
            "button", name=f"Remove unfinished Paper {next_stopped_run['number']}"
        )
        expect(remove_second).to_be_visible(timeout=2000)
        remove_second.click()
        confirm_second = owner.get_by_role(
            "dialog", name=f"Confirm removing unfinished paper {next_stopped_run['number']}"
        )
        confirm_second.get_by_role("button", name="Confirm", exact=True).click()
        expect(confirm_second).not_to_be_visible(timeout=500)
        second_row = owner.locator(f'[data-paper-run="{next_stopped_run["run_id"]}"]')
        expect(second_row).to_have_count(0, timeout=5000)
        expect(first_row).to_have_count(0, timeout=6000)
        owner.wait_for_function(
            """async removed => {
              const response = await fetch('/api/projects/papers?' +
                new URLSearchParams({path: removed.path}), {cache:'no-store'});
              const data = await response.json();
              return removed.ids.every(id => !data.runs.some(run => run.run_id === id)) &&
                data.runs.some(run => run.run_id === removed.active && run.status === 'active');
            }""",
            arg={
                "path": path,
                "ids": [stopped_run["run_id"], next_stopped_run["run_id"]],
                "active": active_run["run_id"],
            },
            timeout=12000,
        )
        # Both deletion and preservation of the active run were verified
        # together in the same browser identity above.
        released_active = owner_context.request.post(
            ui + "/api/__fixture/collaboration-paper-release",
            headers={"Origin": ui},
            data={"path": path, "run_id": active_run["run_id"]},
        )
        assert released_active.status == 200, released_active.text()
        # A published reservation must remain controllable while the score
        # is active, including after browser reload and across identities.
        scoring = owner_context.request.post(
            ui + "/api/__fixture/collaboration-scoring-start",
            headers={"Origin": ui},
            data={"path": path},
        )
        assert scoring.status == 200, scoring.text()
        scoring_run = get_json(scoring)
        owner.reload()
        disclosure = owner.get_by_role("button", name="Papers", exact=True)
        if disclosure.get_attribute("aria-expanded") == "false":
            disclosure.click()
        stop = owner.get_by_role("button", name=f"Stop Paper {scoring_run['number']}")
        expect(stop).to_be_visible(timeout=20000)
        expect(owner.locator(".paper-activity-line").filter(has_text="Waiting")).to_have_text(
            "Waiting", timeout=20000
        )
        # The actual lightweight global endpoint must retain the paper's
        # activity after PDF publication, not just the detailed project view.
        for account in (owner_context, member_context):
            activity_response = account.request.get(ui + "/api/projects/recent/activity")
            assert activity_response.ok, activity_response.text()
            global_row = next(
                row for row in get_json(activity_response)["projects"] if row["id"] == project_id
            )
            assert global_row["paper_activity"] == "active", global_row
        owner.wait_for_function(
            """() => {
                const href = document.querySelector('link[rel="icon"]')?.getAttribute('href');
                return href?.startsWith('data:image/svg+xml,')
                    && decodeURIComponent(href).includes('fill="#55bd70"');
            }""",
            timeout=10000,
        )
        member.reload()
        member_disclosure = member.get_by_role("button", name="Papers", exact=True)
        if member_disclosure.get_attribute("aria-expanded") == "false":
            member_disclosure.click()
        expand_scoring = member.get_by_role(
            "button", name=f"Expand steps for Paper {scoring_run['number']}"
        )
        expect(expand_scoring).to_be_visible(timeout=20000)
        expand_scoring.click()
        expect(member.get_by_text("Scoring", exact=True).first).to_be_visible(timeout=20000)
        expect(
            member.get_by_role("button", name=f"Stop Paper {scoring_run['number']}")
        ).to_have_count(0)
        # Observe the actual Stop response before navigating. Mock auth must
        # permit this provider-free control but not new inference admissions.
        with owner.expect_response(
            lambda response: (
                response.url.split("?")[0].endswith("/api/projects/papers/cancel")
                and response.request.method == "POST"
            ),
            timeout=20000,
        ) as stop_response:
            stop.click()
        assert stop_response.value.ok, stop_response.value.status
        assert get_json(stop_response.value)["stop_requested"] is True
        # Playwright treats an async wait_for_function predicate's Promise as
        # truthy even when it resolves to false. Poll decoded HTTP responses
        # until the specific run has actually reached its durable terminal state.
        deadline = time.monotonic() + 20
        while True:
            progress_response = owner_context.request.get(
                ui + "/api/projects/papers/progress", params={"path": path}
            )
            assert progress_response.ok, progress_response.status
            stopped_run = next(
                row
                for row in get_json(progress_response)["runs"]
                if row["run_id"] == scoring_run["run_id"]
            )
            if (
                stopped_run["status"] == "complete"
                and not stopped_run["can_control"]
                and "scoring did not finish" in stopped_run["progress"].get("detail", "")
            ):
                break
            assert time.monotonic() < deadline, stopped_run
            time.sleep(0.1)
        owner.reload()
        expect(stop).to_have_count(0)
        activity_response = owner_context.request.get(ui + "/api/projects/recent/activity")
        assert activity_response.ok, activity_response.text()
        global_row = next(
            row for row in get_json(activity_response)["projects"] if row["id"] == project_id
        )
        assert global_row["paper_activity"] != "active", global_row
        response = owner_context.request.get(
            ui + f"/api/projects/papers/{scoring_run['paper_id']}/pdf",
            params={"path": path},
        )
        assert response.status == 200, response.text()
        assert (
            response.body() == (ROOT / "tests/fixtures/sigma-valid-sample-paper.pdf").read_bytes()
        )
        scored = owner_context.request.post(
            ui + "/api/__fixture/collaboration-scoring-result",
            headers={"Origin": ui},
            data={"path": path, "paper_id": scoring_run["paper_id"]},
        )
        assert scored.status == 200, scored.text()
        assert get_json(scored)["total"] == 58
        listing = owner_context.request.get(
            ui + "/api/projects/papers",
            params={"path": path, "include_runs": "false"},
        )
        assert listing.status == 200, listing.text()
        saved = next(
            row for row in get_json(listing)["papers"] if row["paper_id"] == scoring_run["paper_id"]
        )
        assert saved["score_status"] == "current", saved["score_status"]
        assert saved["score"]["total"] == 58
        # A fresh authenticated page cannot retain an old page's in-flight
        # response or stale run/selection state across navigation.
        score_page = owner_context.new_page()
        score_page.goto(url)
        browser_listing = score_page.evaluate(
            """async path => {
                const response = await fetch('/api/projects/papers?' +
                    new URLSearchParams({path, include_runs: 'false'}), {cache:'no-store'});
                if (!response.ok) throw new Error('Paper listing HTTP ' + response.status);
                return await response.json();
            }""",
            path,
        )
        browser_saved = next(
            row for row in browser_listing["papers"] if row["paper_id"] == scoring_run["paper_id"]
        )
        assert browser_saved["score_status"] == "current", browser_saved["score_status"]
        assert browser_saved["score"]["total"] == 58
        disclosure = score_page.get_by_role("button", name="Papers", exact=True)
        expect(disclosure).to_be_visible(timeout=20000)
        if disclosure.get_attribute("aria-expanded") == "false":
            disclosure.click()
        expect(disclosure).to_have_attribute("aria-expanded", "true", timeout=20000)
        card = score_page.locator(
            f'article.saved-paper-card[data-paper-id="{scoring_run["paper_id"]}"]'
        )
        try:
            expect(card).to_be_visible(timeout=20000)
            score_button = card.locator("button.paper-inline-score")
            expect(score_button).to_have_text("Score 58/100", timeout=20000)
            expect(score_button).to_be_enabled()
            score_button.click()
        except (AssertionError, PlaywrightTimeoutError):
            print(
                "Paper score card diagnostic:",
                score_page.locator("#papers-pane-content").inner_text(timeout=2000),
            )
            raise
        dialog = score_page.get_by_role("dialog", name="Paper Score")
        expect(dialog.get_by_role("region", name="Score summary")).to_contain_text("58/100")
        status = dialog.get_by_role("region", name="Assessment status")
        expect(status).to_contain_text("Editorial assessment: unverified")
        expect(status).not_to_contain_text("Reader assessment:")
        expect(status).to_contain_text("does not qualify for a quality star")
        rows = dialog.locator(".paper-score-categories > details")
        expect(rows).to_have_count(6)
        findings = dialog.locator(".paper-score-findings")
        assert findings.evaluate(
            """element => element.previousElementSibling.classList.contains('paper-score-categories')"""
        )
        summaries = dialog.locator(
            ".paper-score-categories > details > summary, .paper-score-findings > summary"
        )
        expect(summaries).to_have_count(7)
        assert summaries.evaluate_all(
            """rows => rows.every(row => !row.parentElement.open &&
                row.querySelectorAll(':scope > svg.disclosure-chevron').length === 1 &&
                row.getBoundingClientRect().height >= 44)"""
        )
        styles = summaries.evaluate_all(
            """rows => rows.map(row => {
                const arrow = getComputedStyle(row.querySelector('svg'));
                return [arrow.width, arrow.height, arrow.stroke, arrow.strokeWidth];
            })"""
        )
        assert all(style == styles[0] for style in styles)
        # One strong full-width boundary; row dividers and disclosure
        # alignment survive the narrower score-dialog body padding.
        original_viewport = score_page.viewport_size
        assert original_viewport is not None
        for width in (1000, 390):
            score_page.set_viewport_size({"width": width, "height": 900})
            boundary = findings.evaluate(
                """element => {
                    const body = element.parentElement;
                    const header = body.previousElementSibling;
                    const categories = element.previousElementSibling;
                    const rows = [...categories.children].map(row => getComputedStyle(row));
                    const style = getComputedStyle(element);
                    const headerStyle = getComputedStyle(header);
                    const box = element.getBoundingClientRect();
                    const bodyBox = body.getBoundingClientRect();
                    const firstHeading = categories.querySelector('summary')
                        .getBoundingClientRect();
                    const findingsHeading = element.querySelector('summary')
                        .getBoundingClientRect();
                    return {
                        rowBorders: rows.map(row => row.borderBottomWidth),
                        top: style.borderTopWidth,
                        bottom: style.borderBottomWidth,
                        solid: style.borderTopStyle === 'solid',
                        headerColor: style.borderTopColor === headerStyle.borderBottomColor,
                        left: box.left - bodyBox.left - body.clientLeft,
                        right: bodyBox.left + body.clientLeft + body.clientWidth - box.right,
                        aligned: Math.abs(firstHeading.left - findingsHeading.left) < 1,
                    };
                }"""
            )
            assert boundary["rowBorders"] == ["1px"] * 5 + ["0px"], boundary
            assert boundary["top"] == "2px" and boundary["bottom"] == "0px", boundary
            assert boundary["solid"] and boundary["headerColor"], boundary
            assert abs(boundary["left"]) < 1 and abs(boundary["right"]) < 1, boundary
            assert boundary["aligned"], boundary
        score_page.set_viewport_size(original_viewport)
        first = summaries.first
        first.focus()
        first.press("Enter")
        expect(rows.first.locator(".paper-score-assessment")).to_be_visible()
        first.press("Space")
        expect(rows.first.locator(".paper-score-assessment")).to_be_hidden()
        findings.locator("summary").first.click()
        expect(findings).to_contain_text("Deterministic coverage limitation.")
        expect(findings.locator(".paper-score-category-detail")).to_be_visible()
        dialog.get_by_role("button", name="Close paper score").click()
        score_page.close()
        for home in homes:
            home.close()

        # Do not unfreeze synthetic per-read progression while both live
        # browser tabs are polling: they can finish the queued simulation
        # before the handoff assertion. Stop the current holder first, then
        # allow exactly the normal queued-to-running transition.
        running_id = next(
            run_id
            for run_id in (first_run["id"], second_run["id"])
            if statuses[run_id] == "running"
        )
        queued_id = second_run["id"] if running_id == first_run["id"] else first_run["id"]
        actors = {first_run["id"]: owner_context, second_run["id"]: member_context}
        for actor, foreign in (
            (owner_context, second_run["id"]),
            (member_context, first_run["id"]),
        ):
            forbidden = actor.request.post(
                ui + f"/api/projects/research-sessions/{foreign}/control",
                headers={"Origin": ui},
                data={"path": path, "action": "stop"},
            )
            assert forbidden.status >= 400, (forbidden.status, forbidden.text())
        # Stop only the current slot holder, regardless of which browser won.
        stopped = actors[running_id].request.post(
            ui + f"/api/projects/research-sessions/{running_id}/control",
            headers={"Origin": ui},
            data={"path": path, "action": "stop"},
        )
        assert stopped.status == 200, stopped.text()
        # Permit queued->running admission but continue holding stage-1 progress.
        # Otherwise two browser polls may finish the promoted mock before its
        # creator sends Stop, masking the handoff we intend to verify.
        armed_handoff = owner_context.request.post(
            ui + "/api/__fixture/collaboration-arm-freeze-sessions",
            headers={"Origin": ui},
            data={"path": path},
        )
        assert armed_handoff.status == 200, armed_handoff.text()
        visible = get_json(
            member_context.request.get(
                ui + "/api/projects/research-sessions", params={"path": path}
            )
        )["sessions"]
        latest = {item["id"]: item for item in visible}
        assert latest[running_id]["status"] == "stopped", latest
        assert latest[queued_id]["status"] == "running", latest
        assert latest[queued_id]["created_by"] == (
            OWNER if queued_id == first_run["id"] else COLLABORATOR
        )
        own_stop = actors[queued_id].request.post(
            ui + f"/api/projects/research-sessions/{queued_id}/control",
            headers={"Origin": ui},
            data={"path": path, "action": "stop"},
        )
        assert own_stop.status == 200, own_stop.text()
        unfrozen = owner_context.request.post(
            ui + "/api/__fixture/collaboration-unfreeze-sessions",
            headers={"Origin": ui},
        )
        assert unfrozen.status == 200, unfrozen.text()
        # Verify both creators' Stop checkpoints persist after unfreezing.
        check = {}
        for _attempt in range(30):
            check = get_json(
                owner_context.request.get(
                    ui + "/api/projects/research-sessions", params={"path": path}
                )
            )
            stopped_rows = [
                row for row in check["sessions"] if row["id"] in {first_run["id"], second_run["id"]}
            ]
            if len(stopped_rows) == 2 and all(row["status"] == "stopped" for row in stopped_rows):
                break
            time.sleep(0.1)
        assert {row["id"] for row in check["sessions"]} >= {
            first_run["id"],
            second_run["id"],
        }
        assert all(
            row["status"] == "stopped"
            for row in check["sessions"]
            if row["id"] in {first_run["id"], second_run["id"]}
        ), check
        # Owner catalog standards are projected into the SAVED shared project.
        # A member's own custom types/preferences must not override them.
        standards_before = get_json(owner_context.request.get(ui + "/api/project-types"))
        owner_custom = [
            entry for entry in standards_before["project_types"] if entry["user_defined"]
        ]
        owner_standards = "https://example.org/shared-research-743"
        owner_publication = "https://example.org/shared-publication-743"
        standards_saved = owner_context.request.put(
            ui + "/api/project-types",
            headers={"Origin": ui},
            data={
                "project_types": owner_custom,
                "expected_revision": standards_before["revision"],
                "builtin_custom_references": {
                    "mathematical": {
                        "research_standards_references": [
                            {"name": "Owner research standard", "url": owner_standards}
                        ],
                        "publication_standards_references": [
                            {"name": "Owner publication standard", "url": owner_publication}
                        ],
                    }
                },
            },
        )
        assert standards_saved.status == 200, standards_saved.text()
        owner_snapshot = get_json(
            owner_context.request.get(ui + "/api/projects/inspect", params={"path": path})
        )["project"]["project_type_snapshot"]
        member_snapshot = get_json(
            member_context.request.get(ui + "/api/projects/inspect", params={"path": path})
        )["project"]["project_type_snapshot"]
        assert member_snapshot == owner_snapshot
        after_standards = get_json(
            member_context.request.get(ui + "/api/projects/inspect", params={"path": path})
        )["project"]
        assert after_standards["problem"] == amended
        assert after_standards["difficulty"] == "hard"
        assert after_standards["title"] == title
        for field, fragment in (
            ("research_standards_references", "shared-research-743"),
            ("publication_standards_references", "shared-publication-743"),
        ):
            assert any(fragment in entry["url"] for entry in member_snapshot[field]), (
                field,
                member_snapshot[field],
            )
        member_types = get_json(member_context.request.get(ui + "/api/project-types"))
        assert not member_types["builtin_custom_references"].get("mathematical"), (
            "The owner's private type catalog leaked into a collaborator account"
        )

        # Submit TWO distinct Source Material additions before awaiting either
        # response: actual overlap across the existing signed-in N/Z browsers.
        owner_link = "https://example.org/owner-source-743"
        member_link = "https://example.org/member-source-743"
        submit_script = """({path, url}) => {
          window.sigmaSharedAdd = fetch('/api/projects/evidence/link', {
            method:'POST', headers:{'Content-Type':'application/json'},
            body:JSON.stringify({path, url})
          }).then(async r => ({status:r.status, data:await r.json()}))
            .catch(e => ({status:0, error:String(e)}));
        }"""
        owner.evaluate(submit_script, {"path": path, "url": owner_link})
        member.evaluate(submit_script, {"path": path, "url": member_link})
        owner_added = owner.evaluate("() => window.sigmaSharedAdd")
        member_added = member.evaluate("() => window.sigmaSharedAdd")
        assert owner_added["status"] == member_added["status"] == 200, (
            owner_added,
            member_added,
        )
        assert owner_added["data"]["id"] != member_added["data"]["id"]
        for account in (owner_context, member_context):
            sources = get_json(
                account.request.get(ui + "/api/projects/evidence", params={"path": path})
            )["files"]
            assert {owner_link, member_link} <= {
                entry.get("url") for entry in sources if entry.get("kind") == "link"
            }

        # Both *already open* project pages must show the other user's
        # committed addition; API visibility alone is not collaboration UI.
        for page, remote_link in ((owner, member_link), (member, owner_link)):
            project_toggle = page.get_by_role("button", name="Project", exact=True).first
            expect(project_toggle).to_be_visible()
            if project_toggle.get_attribute("aria-expanded") == "false":
                project_toggle.click()
            expect(page.locator(f'.sigma-supplied-evidence a[href="{remote_link}"]')).to_have_count(
                1, timeout=20000
            )

        duplicate = member_context.request.post(
            ui + "/api/projects/evidence/link",
            headers={"Origin": ui},
            data={"path": path, "url": owner_link},
        )
        assert duplicate.status == 200, duplicate.text()
        assert get_json(duplicate)["id"] == owner_added["data"]["id"]

        # Overlapping edit of ONE link must reject the stale write; it may
        # not replace another collaborator's committed change.
        revised_owner_link = "https://example.org/owner-source-revised-743"
        bypass = member_context.request.put(
            ui + f"/api/projects/evidence/{owner_added['data']['id']}/link",
            headers={"Origin": ui},
            data={"path": path, "url": "https://example.org/unversioned-source-743"},
        )
        assert bypass.status >= 400, bypass.text()
        assert "original URL" in bypass.text()
        # Start an inline edit in N, then have Z change that same link.
        # The committed update must cancel N's stale editor, never merge it.
        member_owner_row = member.locator(".sigma-evidence-row").filter(
            has=member.locator(f'a[href="{owner_link}"]')
        )
        member_owner_row.get_by_role("button", name="Edit Source Material link").click()
        expect(member.get_by_role("textbox", name="Source Material link")).to_be_visible()
        changed = owner_context.request.put(
            ui + f"/api/projects/evidence/{owner_added['data']['id']}/link",
            headers={"Origin": ui},
            data={
                "path": path,
                "url": revised_owner_link,
                "expected_url": owner_link,
            },
        )
        assert changed.status == 200, changed.text()
        expect(member.locator(".sigma-supplied-evidence")).to_contain_text(
            "This Source Material changed in another window. Your edit was cancelled.",
            timeout=20000,
        )
        expect(member.get_by_role("textbox", name="Source Material link")).to_have_count(0)
        stale = member_context.request.put(
            ui + f"/api/projects/evidence/{owner_added['data']['id']}/link",
            headers={"Origin": ui},
            data={
                "path": path,
                "url": "https://example.org/stale-source-743",
                "expected_url": owner_link,
            },
        )
        assert stale.status >= 400, stale.text()
        assert "changed by another collaborator" in stale.text()
        sources = get_json(
            member_context.request.get(ui + "/api/projects/evidence", params={"path": path})
        )["files"]
        assert any(entry.get("url") == revised_owner_link for entry in sources)
        assert not any(
            entry.get("url") == "https://example.org/stale-source-743" for entry in sources
        )

        # Use distinct valid PDF bytes so the existing duplicate-upload
        # test is independent of the earlier active-session attachment.
        pdf = (ROOT / "tests/fixtures/sigma-valid-sample-paper.pdf").read_bytes()
        pdf += b"\n% Independent collaboration duplicate-upload fixture\n"
        uploaded = []
        for account in (owner_context, member_context):
            result = account.request.post(
                ui + "/api/projects/evidence",
                headers={"Origin": ui, "Content-Type": "application/pdf"},
                params={"path": path, "filename": "shared-source-743.pdf"},
                data=pdf,
            )
            assert result.status == 200, result.text()
            uploaded.append(get_json(result))
        assert uploaded[0]["id"] == uploaded[1]["id"], uploaded
        sources = get_json(
            owner_context.request.get(ui + "/api/projects/evidence", params={"path": path})
        )["files"]
        assert sum(entry.get("sha256") == uploaded[0]["sha256"] for entry in sources) == 1

        owner.get_by_role("button", name="Project settings", exact=True).click()
        owner_dialog = owner.get_by_role("dialog", name="Project Settings")
        owner_dialog.get_by_role("button", name=f"Remove {COLLABORATOR}").click()
        # No delayed draft or click-batching race may make Close save the old ACL.
        expect(owner_dialog.get_by_role("button", name=f"Remove {COLLABORATOR}")).to_have_count(0)
        owner_dialog.get_by_role("button", name="Close Project Settings").click()
        # Wait for the revision-fenced save before testing access revocation.
        expect(owner_dialog).not_to_be_visible(timeout=20000)
        committed = get_json(
            owner_context.request.get(ui + "/api/projects/collaboration", params={"path": path})
        )
        assert COLLABORATOR not in committed["collaborators"], (
            "Settings closed without committing the collaborator revocation",
            committed["collaborators"],
        )

        # Revocation must be enforced by the server, not just by a hidden icon.
        revoked = member_context.request.get(ui + "/api/projects/inspect", params={"path": path})
        assert revoked.status in {400, 401, 403, 404}, revoked.text()
        recent = get_json(member_context.request.get(ui + "/api/projects/recent"))
        assert all(row["path"] != path for row in recent["projects"])
        owner.goto(ui)
        owner.get_by_role("tab", name="My Work").click()
        expand_saved_group(owner)
        expect(owner.get_by_role("button", name=f"Manage collaborators for {title}")).to_have_count(
            0
        )
        assert Path(path).is_dir() and (Path(path) / "project.json").is_file(), (
            "Revocation must not move or delete the owner's project"
        )

        # The My Work X for an invited collaborator must actually revoke
        # membership, not merely hide the recent entry until the next poll.
        owner.goto(url)
        owner.get_by_role("button", name="Project settings", exact=True).click()
        owner_dialog = owner.get_by_role("dialog", name="Project Settings")
        owner_dialog.get_by_role("button", name="Add collaborator").click()
        invite = owner_dialog.get_by_label("New collaborator email")
        invite.fill(COLLABORATOR)
        invite.press("Tab")
        owner_dialog.get_by_role("button", name="Close Project Settings").click()
        expect(owner_dialog).not_to_be_visible(timeout=20000)
        member.goto(ui)
        member.get_by_role("tab", name="My Work").click()
        expand_saved_group(member)
        leave = member.get_by_role("button", name="Stop collaborating on this project")
        expect(leave).to_be_visible()
        leave.click()
        confirm = member.get_by_role("group", name=f"Confirm remove {title}")
        confirm.get_by_role("button", name="Confirm").click()
        expect(leave).to_have_count(0)
        after_leave = member_context.request.get(
            ui + "/api/projects/inspect", params={"path": path}
        )
        assert after_leave.status in {400, 401, 403, 404}, after_leave.text()
        owner_membership = get_json(
            owner_context.request.get(ui + "/api/projects/collaboration", params={"path": path})
        )
        assert COLLABORATOR not in owner_membership["collaborators"]
        assert Path(path).is_dir() and (Path(path) / "project.json").is_file(), (
            "Leaving must not delete the owner's project"
        )

        verify_new_windows_inherit_latest_google_account(browser, ui)
        owner_context.close()
        member_context.close()
        browser.close()


def verify_new_windows_inherit_latest_google_account(browser, ui: str) -> None:
    """One browser profile: each existing window stays put, a new one gets latest."""
    context = browser.new_context(viewport={"width": 1440, "height": 930})
    auth_requests = []
    auth_paths = {
        ui + "/api/cloud-auth/window/adopt",
        ui + "/api/cloud-auth/status",
        ui + "/api/cloud-auth/mock/select",
    }

    def remember_auth_request(request):
        if request.url.split("?", 1)[0] in auth_paths:
            auth_requests.append(request)
            del auth_requests[:-60]

    # Observe completed requests without intercepting, retrying or changing
    # browser behavior. Decode and report only if the inheritance check fails.
    context.on("requestfinished", remember_auth_request)

    def report_auth_failure(windows):
        for request in auth_requests:
            try:
                response = request.response()
                headers = request.all_headers()
                window_id = headers.get("x-sigma-window", "")
                cookie_names = {
                    cookie.partition("=")[0].strip()
                    for cookie in headers.get("cookie", "").split(";")
                }
                path = request.url.split("?", 1)[0].removeprefix(ui)
                window_name = "other"
                for name, page in windows.items():
                    if request.frame.page == page:
                        window_name = name
                        break
                scoped_cookie = bool(window_id) and f"sigma_session_{window_id}" in cookie_names
                record = {
                    "window": window_name,
                    "path": path,
                    "http_status": response.status if response is not None else None,
                    "window_header_present": bool(window_id),
                    "latest_cookie_present": "sigma_session" in cookie_names,
                    "scoped_cookie_present": scoped_cookie,
                }
                if response is not None and path != "/api/cloud-auth/mock/select":
                    try:
                        data = response.json()
                    except (PlaywrightError, ValueError):
                        # Older response bodies may no longer exist after navigation.
                        data = None
                        record["body_unavailable"] = True
                    if isinstance(data, dict):
                        for key in ("ready", "authenticated", "scoped", "adopted"):
                            if isinstance(data.get(key), bool):
                                record[key] = data[key]
                        if path == "/api/cloud-auth/status":
                            user = data.get("user")
                            email = user.get("email") if isinstance(user, dict) else None
                            record["account"] = "other"
                            if isinstance(email, str) or email is None:
                                record["account"] = {
                                    OWNER: "owner",
                                    COLLABORATOR: "collaborator",
                                    None: "signed-out",
                                }.get(email, "other")
                print("AUTH INHERITANCE DIAGNOSTIC", record, flush=True)
            except PlaywrightError as error:
                # Never print raw URLs, headers, payloads or exception text.
                print("AUTH INHERITANCE DIAGNOSTIC unavailable", type(error).__name__, flush=True)

    try:

        def open_window():
            page = context.new_page()
            page.goto(ui)
            page.wait_for_function(
                "window.sessionStorage.getItem('sigma.auth.windowScoped') === 'yes'"
            )
            return page

        def account(page):
            return page.evaluate(
                """async () => {
                  const response = await fetch('/api/cloud-auth/status', {cache: 'no-store'});
                  const status = await response.json();
                  return status.user?.email ?? null;
                }"""
            )

        def sign_in(page, identity):
            code = page.evaluate(
                """async identity => {
                  const response = await fetch('/api/cloud-auth/mock/select?identity='
                    + encodeURIComponent(identity), {method: 'POST'});
                  return response.status;
                }""",
                identity,
            )
            assert code == 204, code
            page.reload()

        first = open_window()
        assert account(first) is None
        sign_in(first, "member-a")
        assert account(first) == OWNER

        # New windows pin the most recent sign-in, but existing windows
        # retain their identities when another one switches accounts.
        second = open_window()
        assert account(second) == OWNER
        first_id = first.evaluate("sessionStorage.getItem('sigma.auth.window')")
        second_id = second.evaluate("sessionStorage.getItem('sigma.auth.window')")
        assert first_id != second_id
        sign_in(second, "member-b")
        assert account(second) == COLLABORATOR
        assert account(first) == OWNER

        third = open_window()
        third_account = account(third)
        if third_account != COLLABORATOR:
            report_auth_failure({"first": first, "second": second, "third": third})
        assert third_account == COLLABORATOR

        # window.open can copy sessionStorage. The child must get its own ID.
        with first.expect_popup() as popup_info:
            first.evaluate("window.open('/', '_blank')")
        popup = popup_info.value
        popup.wait_for_load_state("domcontentloaded")
        popup.wait_for_function(
            "previous => window.sessionStorage.getItem('sigma.auth.window') !== previous",
            arg=first_id,
        )
        popup.wait_for_function(
            "window.sessionStorage.getItem('sigma.auth.windowScoped') === 'yes'"
        )
        assert popup.evaluate("sessionStorage.getItem('sigma.auth.window')") != first_id
        assert account(popup) == COLLABORATOR
        assert account(first) == OWNER

        # The first actual pill click in a newly opened window must log out,
        # even when the auxiliary research-preservation request is unavailable.
        # Previously that failure aborted the click before logout was attempted.
        third.route(
            "**/api/projects/research-presence/auth-handoff",
            lambda route: route.fulfill(
                status=503,
                content_type="application/json",
                body='{"error":"Temporary handoff failure"}',
            ),
        )
        logout_requests = []
        third.on(
            "request",
            lambda request: (
                logout_requests.append(request)
                if request.url.endswith("/api/cloud-auth/logout")
                else None
            ),
        )
        third.get_by_role("button", name="Sign out of Google", exact=True).click()
        expect(third.get_by_role("link", name="Sign in with Google")).to_be_visible()
        assert len(logout_requests) == 1
        assert account(third) is None
        assert account(first) == OWNER
        assert account(second) == COLLABORATOR
        assert account(popup) == COLLABORATOR

        # Signing out the most recent login leaves existing pinned sessions
        # untouched but means a future new window starts signed out.
        code = second.evaluate(
            """async () => (await fetch('/api/cloud-auth/logout', {method: 'POST'})).status"""
        )
        assert code == 204
        second.reload()
        assert account(second) is None
        assert account(first) == OWNER
        assert account(third) is None
        assert account(popup) == COLLABORATOR
        fourth = open_window()
        assert account(fourth) is None
    finally:
        context.close()


def main() -> None:
    api_port, ui_port = free_port(), free_port()
    while api_port == ui_port:
        ui_port = free_port()
    api, ui = f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{ui_port}"
    with TemporaryDirectory(prefix="sigma-local-collaboration-") as temporary:
        root = Path(temporary)
        auth, workspaces, projects, state = (
            root / "auth",
            root / "workspaces",
            root / "projects",
            root / "state",
        )
        for folder in (auth, workspaces, projects, state):
            folder.mkdir(mode=0o700)
        env = os.environ.copy()
        env.update(
            {
                "SIGMA_CLOUD_AUTH_ENABLED": "true",
                "SIGMA_CLOUD_AUTH_LOCAL": "true",
                "SIGMA_MOCK_AUTH": "1",
                "SIGMA_LOCAL_AUTO_ADMIN": "false",
                "SIGMA_CLOUD_PUBLIC_ORIGIN": ui,
                "GOOGLE_OIDC_CLIENT_ID": "fixture.apps.googleusercontent.com",
                "GOOGLE_OIDC_CLIENT_SECRET": "fixture-secret",
                "SIGMA_CLOUD_ADMIN_CONTACT_EMAIL": "fixture-admin@example.org",
                "SIGMA_CLOUD_AUTH_HOME": str(auth),
                "SIGMA_CLOUD_WORKSPACES_ROOT": str(workspaces),
                "SIGMA_PROJECTS_ROOT": str(projects),
                "SIGMA_STATE_DIR": str(state),
                "SIGMA_API_TARGET": api,
            }
        )
        api_log, ui_log = root / "api.log", root / "ui.log"
        processes: list[subprocess.Popen] = []
        with api_log.open("w") as api_output, ui_log.open("w") as ui_output:
            try:
                backend = subprocess.Popen(
                    [
                        str(ROOT / ".venv/bin/python"),
                        "-m",
                        "uvicorn",
                        "collaboration_provider_fixture:app",
                        "--app-dir",
                        str(ROOT / "browser_checks"),
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(api_port),
                        "--log-level",
                        "warning",
                    ],
                    cwd=ROOT,
                    env=env,
                    stdout=api_output,
                    stderr=subprocess.STDOUT,
                )
                processes.append(backend)
                wait_for(api + "/api/ui-instance", backend, api_log)
                frontend = subprocess.Popen(
                    [
                        "npm",
                        "--prefix",
                        str(ROOT / "frontend"),
                        "run",
                        "dev",
                        "--",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        str(ui_port),
                        "--strictPort",
                    ],
                    cwd=ROOT,
                    env=env,
                    stdout=ui_output,
                    stderr=subprocess.STDOUT,
                )
                processes.append(frontend)
                wait_for(ui + "/", frontend, ui_log)
                exercise(ui, workspaces)
            except BaseException:
                print("Backend log:\n", api_log.read_text()[-5000:])
                print("Frontend log:\n", ui_log.read_text()[-5000:])
                raise
            finally:
                for process in reversed(processes):
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
    print(
        "PASS local browser collaboration: identity isolation, one original path, "
        "membership, shared shortcut, concurrent edits, stale-save rejection, revocation"
    )


if __name__ == "__main__":
    main()
