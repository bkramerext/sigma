"""Real saved-project knowledge GET and browser checks; no research execution."""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import subprocess
import tempfile
import time
from importlib import import_module
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import httpx
from playwright.sync_api import expect, sync_playwright

from sigma import obligation_lifecycle
from sigma.project_obligation_ids import assign_project_obligation_groups

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = ROOT / (
    "docs/evaluations/fixtures/t17-8-answer-free/"
    "live-session-91e96112-27ce-412e-841f-5cbf67cbba75.json"
)


def port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def ready(url: str, process: subprocess.Popen, log: Path) -> None:
    for _ in range(150):
        try:
            if httpx.get(url, timeout=0.4).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if process.poll() is not None:
            break
        time.sleep(0.2)
    raise AssertionError(f"Server did not become ready: {log.read_text()}")


def fixture(path: Path, *, empty: bool) -> tuple[str, Path | None]:
    archive = json.loads(ARCHIVE.read_text())
    project = archive["project"]
    project["id"] = str(uuid4())
    project["schema_version"] = 9
    project["show_advanced_outcome_details"] = True
    path.mkdir()
    (path / "project.json").write_text(json.dumps(project))
    if empty:
        return project["id"], None
    record = archive["research_sessions"][0]
    record["project_id"] = project["id"]
    record["project_path"] = str(path)
    record["status"] = "ended"
    first, second = record["artifacts"][:2]
    note = "Check whether every fixture X is finite."
    paraphrase = "Determine whether every fixture X is finite."
    blocked = "Verify whether the fixture bound applies."
    for artifact in (first, second):
        artifact["project_id"] = project["id"]
        artifact["session_id"] = record["id"]
        artifact["assumptions"] = []
        artifact["objections"] = []
        artifact["objective_review"]["assumptions"] = []
        artifact["objective_review"]["unresolved_objections"] = []
        artifact["investigator_output"]["open_obligations"] = []
        artifact["skeptic_output"]["assumptions_reviewed"] = []
        artifact["skeptic_output"]["unresolved_objections"] = []
        artifact["skeptic_output"]["remaining_obligations"] = []
        artifact["skeptic_output"].pop("model_remaining_obligations", None)
        artifact["skeptic_output"].pop("obligation_reviews", None)
        artifact["skeptic_output"].pop("coordinator_added_obligations", None)
        artifact["skeptic_output"].pop("coordinator_closed_obligations", None)
        artifact["obligation_lifecycle_version"] = 1
    first["open_obligations"] = [note, blocked]
    second["open_obligations"] = [paraphrase]
    group = obligation_lifecycle.group_digest(
        note, strategy_id=first["strategy_id"], assumptions=[]
    )
    dependent = obligation_lifecycle.group_digest(
        blocked, strategy_id=first["strategy_id"], assumptions=[]
    )
    requested = {
        group: [
            obligation_lifecycle.legacy_digest(
                value,
                project_id=project["id"],
                strategy_id=first["strategy_id"],
                assumptions=[],
            )
            for value in (note, paraphrase)
        ],
        dependent: [
            obligation_lifecycle.legacy_digest(
                blocked,
                project_id=project["id"],
                strategy_id=first["strategy_id"],
                assumptions=[],
            )
        ],
    }
    ids, _ = assign_project_obligation_groups(str(path), requested)
    second["obligation_dispositions"] = [
        {
            "obligation_id": ids[dependent],
            "status": "blocked",
            "depends_on": [ids[group]],
            "dependency_rationale": "Requires the foundational fixture bound.",
            "rationale": "Prerequisite not yet supported.",
        },
        {
            "obligation_id": ids[group],
            "status": "addressed",
            "basis_artifact_ids": [first["id"]],
            "basis_step_ids": [],
            "rationale": "Reported fixture closure without matching accepted audit.",
        },
    ]
    # Source fixture is saved evidence, not a provider result. Distinct versions
    # are kept separate; absence of exact accepted audit must remain unknown.
    sources = []
    for index, (state, retracted) in enumerate(
        (("adequate", False), ("partial", False), ("adequate", True))
    ):
        body = f"Fixture mathematical source version {index}."
        digest = hashlib.sha256(body.encode()).hexdigest()
        sources.append(
            {
                "id": "fixture-source",
                "status": "retrieved",
                "retrieval_status": "retrieved",
                "content_sha256": digest,
                "excerpt_sha256": digest,
                "excerpt": body,
                "extraction_quality": {"state": state, "reason": "fixture"},
                "incomplete_extract": state == "partial",
                "retracted": retracted,
            }
        )
    record["supplied_evidence_compilation"] = {"sources": sources}
    record["optional_external_evidence"] = []
    session = path / "research-sessions" / (record["id"] + ".json")
    session.parent.mkdir(exist_ok=True)
    session.write_text(json.dumps(record))
    return project["id"], session


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="sigma-knowledge-browser-") as temporary:
        root = Path(temporary)
        projects = root / "projects"
        projects.mkdir()
        project = projects / "knowledge.sigma"
        empty_project = projects / "empty.sigma"
        project_id, session = fixture(project, empty=False)
        empty_id, _ = fixture(empty_project, empty=True)
        assert session is not None
        original = session.read_bytes()
        identity = project / "research-sessions" / "obligation-ids.json"
        identity_bytes = identity.read_bytes()
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("SIGMA_", "OPENAI_", "ANTHROPIC_"))
        }
        env["SIGMA_PROJECTS_ROOT"] = str(projects)
        for key, name in (
            ("SIGMA_STATE_DIR", "state"),
            ("SIGMA_AUTH_HOME", "auth"),
            ("SIGMA_CLOUD_AUTH_HOME", "cloud-auth"),
        ):
            directory = root / name
            directory.mkdir(mode=0o700)
            env[key] = str(directory)
        (root / "offline_knowledge_api.py").write_text(
            """import httpx
class OfflineClient(httpx.AsyncClient):
    def __init__(self, *args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(
            lambda request: httpx.Response(503, json={'error': 'Offline knowledge fixture'}))
        super().__init__(*args, **kwargs)
httpx.AsyncClient = OfflineClient
from sigma.api import app
"""
        )
        api_port, ui_port = port(), port()
        while ui_port == api_port:
            ui_port = port()
        api_url, ui_url = f"http://127.0.0.1:{api_port}", f"http://127.0.0.1:{ui_port}"
        env["SIGMA_API_TARGET"] = api_url
        api_log, ui_log = root / "api.log", root / "ui.log"
        with api_log.open("w") as api_output, ui_log.open("w") as ui_output:
            api = subprocess.Popen(
                [
                    "uv",
                    "run",
                    "python",
                    "-m",
                    "uvicorn",
                    "offline_knowledge_api:app",
                    "--app-dir",
                    str(root),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(api_port),
                ],
                cwd=ROOT,
                env=env,
                stdout=api_output,
                stderr=subprocess.STDOUT,
            )
            ui = subprocess.Popen(
                [
                    "npm",
                    "--prefix",
                    "frontend",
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
            try:
                ready(api_url + "/openapi.json", api, api_log)
                ready(ui_url, ui, ui_log)
                endpoint = "/api/projects/persistent-research-knowledge"
                response = httpx.get(api_url + endpoint, params={"path": str(project)})
                assert response.status_code == 200, response.text
                data = response.json()
                assert response.headers["cache-control"] == "no-store"
                assert data["project_id"] == project_id
                ledger = data["obligations"]
                assert ledger["counts"]["blocked"] >= 1, ledger
                assert ledger["reported_counts"]["addressed"] > ledger["counts"]["addressed"]
                assert session.read_bytes() == original and identity.read_bytes() == identity_bytes
                assert "provider_input_audit" not in response.text
                # Malformed session metadata cannot hide a healthy sibling.
                malformed = json.loads(original)
                malformed["id"] = str(uuid4())
                malformed.pop("session_number", None)
                malformed["artifacts"] = []
                malformed["steps"] = []
                malformed_path = session.parent / (malformed["id"] + ".json")
                try:
                    malformed_path.write_text(json.dumps(malformed))
                    partial = httpx.get(api_url + endpoint, params={"path": str(project)})
                    assert partial.status_code == 200, partial.text
                    partial_ledger = partial.json()["obligations"]
                    assert partial_ledger["coverage_status"] == "partial"
                    assert partial_ledger["counts"] == ledger["counts"]
                    assert (
                        partial_ledger["unavailable_session_count"]
                        > (ledger["unavailable_session_count"])
                    )
                finally:
                    malformed_path.unlink(missing_ok=True)
                # Duplicate IDs must not authorize evidence or enter the ledger.
                corrupted = json.loads(original)
                duplicate = dict(corrupted["artifacts"][0])
                duplicate["open_obligations"] = ["Ambiguous duplicate must not become knowledge."]
                corrupted["artifacts"].append(duplicate)
                try:
                    session.write_text(json.dumps(corrupted))
                    partial = httpx.get(api_url + endpoint, params={"path": str(project)})
                    assert partial.status_code == 200, partial.text
                    partial_ledger = partial.json()["obligations"]
                    assert partial_ledger["coverage_status"] == "partial"
                    assert "Ambiguous duplicate must not become knowledge." not in partial.text
                    assert all(
                        ref.get("artifact_id") != duplicate["id"]
                        for row in partial_ledger["rows"]
                        for ref in row["source_refs"]
                    )
                finally:
                    session.write_bytes(original)
                empty_data = httpx.get(
                    api_url + endpoint, params={"path": str(empty_project)}
                ).json()
                assert empty_data["project_id"] == empty_id
                assert empty_data["obligations"]["rows"] == []
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(
                        executable_path=os.environ.get("SIGMA_BROWSER_EXECUTABLE"),
                        headless=True,
                    )
                    page = browser.new_page(viewport={"width": 1440, "height": 1000})
                    errors, provider_calls, preference_writes = [], [], []
                    page.on("pageerror", lambda error: errors.append(str(error)))
                    page.on(
                        "request",
                        lambda request: (
                            provider_calls.append(request.url)
                            if request.method == "POST"
                            and any(
                                token in request.url
                                for token in ("generate", "/research-sessions/start", "/agentic")
                            )
                            else None
                        ),
                    )
                    fail_next = [True]

                    def route_api(route):
                        if (
                            "/api/user-preferences/research-settings" in route.request.url
                            and route.request.method not in {"GET", "HEAD", "OPTIONS"}
                        ):
                            preference_writes.append(route.request.url)
                        if endpoint in route.request.url and fail_next[0]:
                            fail_next[0] = False
                            route.fulfill(status=503, json={"error": "Fixture unavailable"})
                        else:
                            route.fulfill(
                                response=route.fetch(
                                    url=route.request.url.replace(ui_url, api_url),
                                    headers={
                                        **route.request.headers,
                                        "origin": "http://127.0.0.1:5173",
                                    },
                                )
                            )

                    page.route("**/api/**", route_api)
                    page.goto(ui_url + "/project?path=" + quote(str(project), safe=""))
                    obligations_group = page.get_by_test_id("knowledge-obligations-disclosure")
                    source_group = page.get_by_test_id("knowledge-source-disclosure")
                    disclosure = obligations_group
                    expect(
                        page.locator(".session-outcome").get_by_test_id(
                            "knowledge-obligations-disclosure"
                        )
                    ).to_be_visible()
                    for group, title in (
                        (obligations_group, "Research ledger: Obligations"),
                        (source_group, "Research ledger: Source quality"),
                    ):
                        expect(group).to_have_count(1)
                        expect(group.locator(":scope > summary")).to_have_attribute(
                            "aria-label", title
                        )
                        expect(group).not_to_have_attribute("open", "")
                        expect(
                            group.locator(":scope > summary > svg.disclosure-chevron")
                        ).to_be_visible()
                    assert disclosure.evaluate(
                        """el => el.closest('.session-outcome') &&
                        el.previousElementSibling?.classList.contains('outcome-source-material') &&
                        el.nextElementSibling?.dataset.testid === 'knowledge-source-disclosure' &&
                        el.nextElementSibling?.nextElementSibling?.classList.contains('research-diagnostics')"""
                    )
                    summary = disclosure.locator(":scope > summary")
                    summary.focus()
                    summary.press("Enter")
                    expect(disclosure.get_by_role("alert")).to_contain_text("unavailable")
                    disclosure.get_by_role("button", name="Retry").click()
                    expect(summary.locator(".knowledge-summary")).to_contain_text("open")
                    summary.click()
                    expect(disclosure).not_to_have_attribute("open", "")
                    expect(summary.locator(".knowledge-summary")).to_be_visible()
                    # Both groups are discoverable before expanding any obligation rows.
                    source_group.locator(":scope > summary").click()
                    expect(source_group).to_have_attribute("open", "")
                    expect(obligations_group).not_to_have_attribute("open", "")
                    source_group.locator(":scope > summary").click()
                    obligations_group.locator(":scope > summary").click()
                    expect(source_group).not_to_have_attribute("open", "")
                    obligations = disclosure.get_by_role("region", name="Obligations")
                    expect(obligations).to_contain_text("Reported addressed:")
                    for status in (
                        "Unresolved",
                        "Actionable",
                        "Blocked",
                        "Addressed",
                        "Superseded",
                        "Retracted",
                        "Unknown",
                    ):
                        term = obligations.locator("dt").get_by_text(status, exact=True)
                        expect(term).to_have_attribute("data-tooltip", re.compile(".+"))
                        expect(term).to_have_attribute("tabindex", "0")
                    from source_quality_view import assert_label_tooltip

                    assert_label_tooltip(
                        page,
                        obligations.locator("dt").get_by_text("Addressed", exact=True),
                        "The saved ledger supports a recorded resolution; this is not independent scientific proof.",
                    )
                    expect(obligations).to_contain_text("Currently supported addressed:")
                    status_picker = obligations.get_by_role("combobox", name="Status", exact=True)
                    expect(status_picker).to_have_text("All")
                    status_picker.click()
                    popup = page.get_by_role("listbox", name="Status", exact=True)
                    expect(popup).to_be_visible()
                    page.keyboard.press("Tab")
                    expect(popup).to_have_count(0)
                    assert not status_picker.evaluate("el => el.contains(document.activeElement)")
                    assert status_picker.evaluate(
                        "el => el.getBoundingClientRect().width < el.closest('.knowledge-filter').clientWidth"
                    )
                    status_picker.focus()
                    status_picker.press("ArrowDown")
                    popup = page.get_by_role("listbox", name="Status", exact=True)
                    expect(popup).to_be_visible()
                    expect(popup.get_by_role("option")).to_have_count(8)
                    assert popup.evaluate(
                        "el => el.matches(':popover-open') && getComputedStyle(el).backgroundColor === 'rgb(9, 21, 34)'"
                    )
                    expect(popup.get_by_role("option", name="All", exact=True)).to_be_focused()
                    for _ in range(3):
                        page.keyboard.press("ArrowDown")
                    expect(popup.get_by_role("option", name="Blocked", exact=True)).to_be_focused()
                    page.keyboard.press("Enter")
                    expect(status_picker).to_have_text("Blocked")
                    expect(status_picker).to_be_focused()
                    expect(popup).not_to_be_visible()
                    statuses = obligations.locator(".knowledge-rows > li .knowledge-row-status")
                    assert statuses.count() > 0
                    assert all(value == "Blocked" for value in statuses.all_text_contents())
                    row = obligations.locator(".knowledge-rows > li").filter(
                        has_text="fixture bound applies"
                    )
                    expect(row).to_have_count(1)
                    row.locator(":scope > details > summary").press("Enter")
                    dependencies = row.locator("summary").filter(has_text="Dependencies ·")
                    expect(dependencies.locator("..")).not_to_have_attribute("open", "")
                    expect(row.get_by_role("button", name="o1", exact=True)).to_have_count(0)
                    dependencies.click()
                    expect(row.get_by_text("Blocking", exact=True)).to_be_visible()
                    expect(row).to_contain_text("Blocking")
                    expect(row).to_contain_text("Requires the foundational fixture bound.")
                    dependency = row.get_by_role("button", name="o1", exact=True)
                    assert dependency.evaluate("""el => {
                        const style = getComputedStyle(el);
                        return style.borderTopWidth === '0px' && style.textDecorationLine.includes('underline')
                            && style.backgroundColor === 'rgba(0, 0, 0, 0)';
                    }""")
                    dependency.click()
                    prerequisite = obligations.locator(".knowledge-rows > li").filter(
                        has_text="Check whether every fixture X is finite."
                    )
                    expect(prerequisite.locator(":scope > details")).to_have_attribute("open", "")
                    expect(prerequisite.locator(".knowledge-subsection[open]")).to_have_count(0)
                    observations = prerequisite.locator("summary").filter(
                        has_text="Original observations ·"
                    )
                    observations.click()
                    expect(prerequisite).to_contain_text("Accepted basis unavailable")
                    expect(prerequisite).to_contain_text("Reported status: Addressed")
                    expect(prerequisite).to_contain_text(
                        "Determine whether every fixture X is finite."
                    )
                    # Verify the pointer through the existing real reveal path.
                    prerequisite.locator("summary").filter(
                        has_text="Original supporting material ·"
                    ).click()
                    original_action = prerequisite.get_by_role(
                        "button", name="Inspect original in Session", exact=False
                    ).first
                    assert original_action.evaluate("""el => {
                        const style = getComputedStyle(el);
                        return style.borderTopWidth === '0px' && style.textDecorationLine.includes('underline')
                            && style.backgroundColor === 'rgba(0, 0, 0, 0)';
                    }""")
                    assert_label_tooltip(
                        page,
                        original_action,
                        "Open the exact saved supporting artifact in its owning session.",
                    )
                    original_action.click()
                    original_record = json.loads(original)
                    first_artifact = original_record["artifacts"][0]["id"]
                    element_id = f"research-artifact-{original_record['id']}-{first_artifact}"
                    artifact = page.locator(f'[id="{element_id}"]')
                    expect(artifact).to_be_visible()
                    page.wait_for_function(
                        "(id) => document.activeElement?.id === id", arg=element_id
                    )
                    if (ROOT / "browser_checks/source_quality_view.py").is_file():
                        assert_source_quality = import_module(
                            "source_quality_view"
                        ).assert_source_quality
                        rows = data["source_quality"]["rows"]
                        assert len(rows) == 3, rows
                        assert any(row["extraction_state"] == "partial" for row in rows)
                        assert any(row["current_use_status"] == "retracted" for row in rows)
                        assert_source_quality(page, rows)
                    else:
                        source_group.locator(":scope > summary").click()
                        expect(
                            source_group.get_by_role("region", name="Source quality")
                        ).to_contain_text("unavailable")
                    page.set_viewport_size({"width": 320, "height": 900})
                    assert disclosure.evaluate("(el) => el.scrollWidth <= el.clientWidth + 1")
                    status_picker.click()
                    expect(popup).to_be_visible()
                    assert popup.evaluate(
                        """el => {
                            const box = el.getBoundingClientRect();
                            return box.left >= 0 && box.right <= innerWidth;
                        }"""
                    )
                    page.keyboard.press("Escape")
                    expect(popup).not_to_be_visible()
                    expect(status_picker).to_be_focused()
                    page.set_viewport_size({"width": 1440, "height": 1000})
                    page.goto(ui_url + "/project?path=" + quote(str(empty_project), safe=""))
                    disclosure.locator(":scope > summary").click()
                    expect(disclosure.get_by_role("region", name="Obligations")).to_contain_text(
                        "No saved obligations"
                    )
                    expect(disclosure).not_to_contain_text("fixture X is finite")
                    assert not errors, errors
                    assert not provider_calls, provider_calls
                    assert not preference_writes, preference_writes
                    browser.close()
                assert session.read_bytes() == original
                assert identity.read_bytes() == identity_bytes
                print(
                    "PASS persistent knowledge real GET/browser, retry, dependency, "
                    "original, empty and read-only"
                )
            finally:
                for process in (ui, api):
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=10)


if __name__ == "__main__":
    main()
