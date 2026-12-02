"""Real saved-project E11 browser acceptance, independent of O11 navigation.

Run on the combined tree with the existing GREEN route and saved archive fixture:
    uv run --with playwright python browser_checks/persistent_source_quality.py
No mock knowledge response, alternate API, provider dispatch, or acquisition.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote
from uuid import uuid4

import httpx
from persistent_research_knowledge import ROOT, fixture, port, ready
from playwright.sync_api import expect, sync_playwright
from source_quality_view import assert_source_quality


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="sigma-source-knowledge-") as temporary:
        root = Path(temporary)
        projects = root / "projects"
        projects.mkdir()
        project = projects / "source.sigma"
        empty_project = projects / "empty.sigma"
        project_id, session = fixture(project, empty=False)
        empty_id, _ = fixture(empty_project, empty=True)
        assert session is not None
        original = session.read_bytes()
        identity = project / "research-sessions" / "obligation-ids.json"
        identity_bytes = identity.read_bytes()
        saved = json.loads(original)
        sources = saved["supplied_evidence_compilation"]["sources"]
        assert len(sources) == 3
        expected_versions = {(row["content_sha256"], row["excerpt_sha256"]): row for row in sources}
        assert len(expected_versions) == 3
        # A foreign saved record must not join even with the same source ID.
        foreign = json.loads(original)
        foreign["id"] = str(uuid4())
        foreign["project_id"] = empty_id
        foreign_file = session.parent / (foreign["id"] + ".json")
        foreign_file.write_text(json.dumps(foreign))
        foreign_bytes = foreign_file.read_bytes()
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
        # Deny provider transport in the real API process; retain local browser
        # traffic to the real endpoint. Any attempted dispatch fails the check.
        forbidden = root / "outbound-attempt"
        (root / "offline_source_api.py").write_text(
            """import httpx
from pathlib import Path
def reject(request):
    Path(__file__).with_name('outbound-attempt').touch()
    raise AssertionError('Unexpected outbound request')
class OfflineClient(httpx.AsyncClient):
    def __init__(self, *args, **kwargs):
        kwargs['transport'] = httpx.MockTransport(reject)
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
                    "offline_source_api:app",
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
                assert response.headers["cache-control"] == "no-store"
                data = response.json()
                assert data["project_id"] == project_id
                source_view = data["source_quality"]
                assert source_view["coverage_status"] == "partial", source_view
                assert source_view["unavailable_session_count"] >= 1
                rows = source_view["rows"]
                assert len(rows) == 3, rows
                assert {(row["content_sha256"], row["extract_sha256"]) for row in rows} == set(
                    expected_versions
                )
                for row in rows:
                    expected = expected_versions[(row["content_sha256"], row["extract_sha256"])]
                    assert row["session_id"] == saved["id"], row
                    assert row["source_id"] == expected["id"], row
                    assert row["retrieval_status"] == "retrieved", row
                    assert row["extraction_state"] == expected["extraction_quality"]["state"]
                    assert row["incomplete_extract"] is expected["incomplete_extract"]
                    assert row["independently_verified"] is False
                    assert row["inspection_status"] == "unknown"
                    assert not row["cited_passage_ids"] and not row["claimed_inspected_passage_ids"]
                    if expected["retracted"]:
                        assert row["current_use_status"] == "retracted"
                        assert row["supplied_passage_ids"] is None
                    if expected["incomplete_extract"]:
                        assert row["document_remainder_status"] == "unavailable_in_saved_extract"
                    assert expected["excerpt"] not in response.text
                assert "provider_input_audit" not in response.text
                empty = httpx.get(api_url + endpoint, params={"path": str(empty_project)})
                assert empty.status_code == 200, empty.text
                assert empty.json()["project_id"] == empty_id
                assert empty.json()["source_quality"]["rows"] == []
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(
                        executable_path=os.environ.get("SIGMA_BROWSER_EXECUTABLE"),
                        headless=True,
                    )
                    page = browser.new_page(viewport={"width": 1440, "height": 1000})
                    errors: list[str] = []
                    requests: list[str] = []
                    page.on("pageerror", lambda error: errors.append(str(error)))

                    def proxy(route):
                        if route.request.url.startswith(
                            ui_url + "/api/projects/research-presence?"
                        ):
                            # The already configured Vite proxy streams presence.
                            # route.fetch would buffer until the live lease closes.
                            route.continue_(
                                headers={
                                    **route.request.headers,
                                    "origin": "http://127.0.0.1:5173",
                                }
                            )
                            return
                        if endpoint in route.request.url:
                            requests.append(route.request.url)
                        route.fulfill(
                            response=route.fetch(
                                url=route.request.url.replace(ui_url, api_url),
                                headers={
                                    **route.request.headers,
                                    "origin": "http://127.0.0.1:5173",
                                },
                            )
                        )

                    page.route("**/api/**", proxy)
                    page.goto(ui_url + "/project?path=" + quote(str(project), safe=""))
                    disclosure = page.get_by_test_id("knowledge-source-disclosure")
                    expect(
                        page.locator(".session-outcome").get_by_test_id(
                            "knowledge-source-disclosure"
                        )
                    ).to_be_visible()
                    expect(disclosure).to_have_count(1)
                    expect(disclosure.locator(":scope > summary")).to_have_attribute(
                        "aria-label", "Research ledger: Source quality"
                    )
                    assert disclosure.evaluate(
                        """el => el.closest('.session-outcome') &&
                        el.previousElementSibling?.dataset.testid === 'knowledge-obligations-disclosure' &&
                        el.previousElementSibling.previousElementSibling?.classList.contains('outcome-source-material') &&
                        (!el.parentElement.querySelector('.research-diagnostics') ||
                         el.nextElementSibling?.classList.contains('research-diagnostics'))"""
                    )
                    expect(disclosure).not_to_have_attribute("open", "")
                    summary = disclosure.locator(":scope > summary")
                    expect(summary.locator(".knowledge-summary")).to_contain_text(
                        "recorded sources"
                    )
                    summary.focus()
                    summary.press("Enter")
                    # This does not touch the obligation original/reveal path.
                    assert_source_quality(page, rows)
                    assert requests, "The real knowledge endpoint must be requested"
                    expect(disclosure.get_by_role("region", name="Source quality")).to_contain_text(
                        "Recorded inventory: partial"
                    )
                    page.set_viewport_size({"width": 1440, "height": 1000})
                    page.goto(ui_url + "/project?path=" + quote(str(empty_project), safe=""))
                    disclosure.locator(":scope > summary").click()
                    section = disclosure.get_by_role("region", name="Source quality")
                    expect(section).to_contain_text("No saved sources in this snapshot")
                    expect(section.locator("details")).to_have_count(0)
                    assert not errors, errors
                    browser.close()
                assert session.read_bytes() == original
                assert identity.read_bytes() == identity_bytes
                assert foreign_file.read_bytes() == foreign_bytes
                assert not forbidden.exists(), "Unexpected outbound transport"
                print("PASS E11 real saved-project source-quality GET and independent browser")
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
