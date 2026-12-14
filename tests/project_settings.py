"""Atomic settings transactions, strict audit, identity and legacy safety."""

import asyncio
import json
import subprocess
import sys
from collections.abc import AsyncGenerator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from sigma import (
    research_preferences,
    research_presence,
    research_sessions,
    section_layout_preferences,
)
from sigma.api import app, research_presence_view
from sigma.project_bundle import import_bundle
from sigma.projects import (
    ProjectError,
    Provenance,
    change_stage,
    create_strategy,
    edit_strategy,
    export_complete_project,
    initialize_project,
    inspect_project,
    project_settings,
    remove_strategy,
    update_project,
)


def rejects(action):
    try:
        action()
    except ProjectError:
        return
    raise AssertionError("Expected safe failure")


def edit(path, values, prior):
    normalized = dict(values)
    normalized["research_mode"] = normalized.pop("investigation_type")
    return update_project(path, **normalized, expected=prior)


def check_section_layout_preference(root: Path, path: Path, sibling: Path) -> None:
    """User-scoped section layout is available, durable and safe on malformed input."""
    uri = "/api/user-preferences/section-layout"
    key = "expand_one_project_section_at_a_time"
    with (
        patch("sigma.research_preferences._root", return_value=root),
        TestClient(app) as client,
    ):
        assert client.get(uri).status_code == 200
        assert client.get(uri).json() == {key: False}
        for bad in (None, 1, "true", [], {}):
            assert client.put(uri, json={key: bad}).status_code == 422
        assert client.put(uri, json={"unknown": True}).status_code == 422
        saved = client.put(uri, json={key: True})
        assert saved.status_code == 200, saved.text
        assert saved.json() == {key: True}
        assert client.get(uri).json() == {key: True}
        assert section_layout_preferences.expand_one_project_section_at_a_time()
        assert "expand_one_project_section_at_a_time" not in json.loads(
            (path / "project.json").read_text()
        )
        assert "expand_one_project_section_at_a_time" not in json.loads(
            (sibling / "project.json").read_text()
        )
        with (
            TemporaryDirectory() as other_root,
            patch("sigma.research_preferences._root", return_value=Path(other_root)),
        ):
            assert client.get(uri).json() == {key: False}
            assert client.put(uri, json={key: True}).status_code == 200
        assert client.get(uri).json() == {key: True}
        with patch(
            "sigma.api.cloud_auth.current_principal",
            return_value=type("Guest", (), {"role": "guest"})(),
        ):
            assert client.get(uri).status_code == 403
            assert client.put(uri, json={key: False}).status_code == 403
        preference_file = root / section_layout_preferences.PREFERENCES
        original = preference_file.read_bytes()
        preference_file.write_text('{"version":1,"expand_one_project_section_at_a_time":"true"}')
        assert client.get(uri).status_code == 400
        assert client.put(uri, json={key: False}).status_code == 400
        preference_file.write_bytes(original)
        assert client.get(uri).json() == {key: True}
        assert client.put(uri, json={key: False}).status_code == 200
        assert client.get(uri).json() == {key: False}
    print("PASS section-layout preference API, persistence, validation, and workspace isolation")


def check_unattended_execution(root: Path, path: Path, sibling: Path) -> None:
    """User scope, fail-closed admission, genuine stream cleanup, copied IDs."""
    with patch("sigma.research_preferences._root", return_value=root):
        assert research_preferences.allow_unattended_background_execution() is False
        assert "allow_unattended_background_execution" not in json.loads(
            (path / "project.json").read_text()
        )
        assert "allow_unattended_background_execution" not in asdict(
            project_settings(inspect_project(path).project)
        )

        async def streamed_browser() -> None:
            response = await research_presence_view(str(path))
            stream = cast(AsyncGenerator[str, None], response.body_iterator)
            assert response.status_code == 200
            assert "connected" in await anext(stream)
            assert research_presence.has_live_viewer(str(path))
            await stream.aclose()
            assert not research_presence.has_live_viewer(str(path))

        asyncio.run(streamed_browser())
        first = research_presence.open_viewer(str(path))
        second = research_presence.open_viewer(str(path))
        assert research_presence.has_live_viewer(str(path))
        research_presence.close_viewer(first)
        assert research_presence.has_live_viewer(str(path))
        with patch("sigma.research_presence.time.time", return_value=10**12):
            assert not research_presence.has_live_viewer(str(path))
        research_presence.close_viewer(second)
        assert not research_presence.has_live_viewer(str(path))

        # Portable imports preserve project IDs, not their canonical storage path.
        clone = root / "unattended-clone.json"
        payload = json.loads(export_complete_project(path))
        import_bundle(payload, clone)
        assert inspect_project(clone).project.id == inspect_project(path).project.id
        clone_viewer = research_presence.open_viewer(str(clone))
        assert research_presence.has_live_viewer(str(clone))
        assert not research_presence.has_live_viewer(str(path))
        research_presence.close_viewer(clone_viewer)

        with TestClient(app) as client:
            uri = "/api/user-preferences/unattended-execution"
            assert client.get(uri).json() == {"allow_unattended_background_execution": False}
            for invalid in ("true", 1, None):
                assert (
                    client.put(
                        uri, json={"allow_unattended_background_execution": invalid}
                    ).status_code
                    == 422
                )
            assert (
                client.put(uri, json={"allow_unattended_background_execution": True}).status_code
                == 200
            )
            assert client.get(uri).json() == {"allow_unattended_background_execution": True}
            # The same user setting is visible from different project contexts;
            # neither project's stored settings or exported bytes were changed.
            assert inspect_project(path).project.id == inspect_project(clone).project.id
            assert inspect_project(sibling).project.id != inspect_project(path).project.id
            assert "allow_unattended_background_execution" not in json.loads(
                (path / "project.json").read_text()
            )

            with (
                TemporaryDirectory() as unrelated,
                patch("sigma.research_preferences._root", return_value=Path(unrelated)),
            ):
                assert client.get(uri).json() == {"allow_unattended_background_execution": False}
            assert client.get(uri).json() == {"allow_unattended_background_execution": True}
            assert (
                client.put(uri, json={"allow_unattended_background_execution": False}).status_code
                == 200
            )

            layout_uri = "/api/user-preferences/section-layout"
            assert client.get(layout_uri).json() == {"expand_one_project_section_at_a_time": False}
            for invalid in ("true", 1, None):
                assert (
                    client.put(
                        layout_uri, json={"expand_one_project_section_at_a_time": invalid}
                    ).status_code
                    == 422
                )
            assert (
                client.put(
                    layout_uri, json={"expand_one_project_section_at_a_time": True}
                ).status_code
                == 200
            )
            assert client.get(layout_uri).json() == {"expand_one_project_section_at_a_time": True}
            with (
                TemporaryDirectory() as unrelated_layout,
                patch("sigma.research_preferences._root", return_value=Path(unrelated_layout)),
            ):
                assert client.get(layout_uri).json() == {
                    "expand_one_project_section_at_a_time": False
                }
            assert section_layout_preferences.expand_one_project_section_at_a_time() is True
            assert (
                client.put(
                    layout_uri, json={"expand_one_project_section_at_a_time": False}
                ).status_code
                == 200
            )

            # A missing/failed SSE connection must not create a browser-funded
            # run that is later mistaken for an unobserved API/CLI session.
            create_strategy(path, "Browser presence", "Investigate a bounded user-visible example.")
            view = inspect_project(path)
            strategy = next((item for item in view.project.strategies if not item.removed_at), None)
            assert strategy is not None
            before = len(research_sessions._all(str(path)))
            response = client.post(
                "/api/projects/research-sessions/start",
                json={
                    "path": str(path),
                    "strategy_id": strategy.id,
                    "expected_project_id": view.project.id,
                    "idempotency_key": str(uuid4()),
                    "expected_binding": "not-reached",
                    "browser_presence_required": True,
                },
            )
            assert response.status_code == 400, response.text
            assert len(research_sessions._all(str(path))) == before
            assert "Browser presence" in response.json().get("error", "")

        # A prior browser visit cannot change an unrelated API/CLI session.
        cli_record = {"browser_presence_required": False}
        assert not research_sessions._stop_advisory_requested(cli_record, str(path))
        browser_record = {"browser_presence_required": True}
        assert research_sessions._stop_advisory_requested(browser_record, str(path))
        assert browser_record["stop_advisory"] is True
        with patch("sigma.research_preferences._root", return_value=root):
            research_preferences.update_unattended_background_execution(True)
        assert not research_sessions._stop_advisory_requested(
            {"browser_presence_required": True}, str(path)
        )
        research_preferences.update_unattended_background_execution(False)
        # The advisory is applied at a safe boundary, with already-accepted
        # provider responses and their evidence retained byte-for-byte.
        completed_step = {"status": "completed", "output": {"claim": "saved evidence"}}
        pending = {
            "status": "running",
            "browser_presence_required": True,
            "steps": [completed_step],
            "strategy_runs": [{"status": "queued", "current_action": "Investigator"}],
        }
        with (
            patch.object(research_sessions, "_outcome", return_value={}),
            patch.object(research_sessions, "_strategy_assessments", return_value=[]),
            patch.object(research_sessions, "_portfolio_decision", return_value={}),
            patch.object(research_sessions, "_event"),
        ):
            assert research_sessions._pause_for_stop_advisory(pending, str(path))
        assert pending["status"] == "paused"
        assert pending["stop_advisory"] is True
        assert pending["steps"] == [completed_step]
    print(
        "PASS user-wide preference, stream lifecycle, absent SSE, distinct imported copies, CLI isolation"
    )


def main():
    with TemporaryDirectory() as directory:
        root = Path(directory)
        # Build provenance belongs to the process that writes the project, not
        # a later checkout HEAD. It is optional for every legacy schema.
        first_commit, second_commit = "a" * 40, "b" * 40
        stamped = root / "stamped.sigma"
        with patch("sigma.projects.build_commit", return_value=first_commit):
            stamped_view = initialize_project(stamped, "Stamped", "Provenance regression")
        assert stamped_view.project.backend_build_commit == first_commit
        assert (
            json.loads((stamped / "project.json").read_text())["backend_build_commit"]
            == first_commit
        )
        prior_stamp = asdict(project_settings(stamped_view.project))
        original_bytes = (stamped / "project.json").read_bytes()
        with patch("sigma.projects.build_commit", return_value=second_commit):
            assert edit(stamped, prior_stamp, prior_stamp) == stamped_view
        assert (stamped / "project.json").read_bytes() == original_bytes
        with patch("sigma.projects.build_commit", return_value=second_commit):
            create_strategy(stamped, "Stamped strategy", "Check saved build identity")
        assert inspect_project(stamped).project.backend_build_commit == second_commit
        from sigma.project_bundle import import_bundle

        portable = json.loads(export_complete_project(stamped))
        assert portable["files"]["project.json"]["backend_build_commit"] == second_commit
        imported = root / "stamped-import.json"
        import_bundle(portable, imported)
        assert inspect_project(imported).project.backend_build_commit == second_commit
        unstamped = root / "unstamped.sigma"
        initialize_project(unstamped, "Unstamped", "Legacy compatibility")
        legacy_content = json.loads((unstamped / "project.json").read_text())
        legacy_content.pop("backend_build_commit", None)
        (unstamped / "project.json").write_text(json.dumps(legacy_content))
        assert inspect_project(unstamped).project.backend_build_commit is None
        with patch("sigma.projects.build_commit", return_value=second_commit):
            create_strategy(unstamped, "Next edit", "Future write stamps the build")
        assert inspect_project(unstamped).project.backend_build_commit == second_commit
        bad_commit = json.loads((stamped / "project.json").read_text())
        bad_commit["backend_build_commit"] = "not-a-sha"
        corrupt_build = root / "corrupt-build.sigma"
        corrupt_build.mkdir()
        (corrupt_build / "project.json").write_text(json.dumps(bad_commit))
        rejects(lambda: inspect_project(corrupt_build))
        print("PASS optional project build SHA creation/edit/no-op/legacy/export/import/validation")
        for version in range(1, 10):
            path = root / f"legacy{version}.sigma"
            initialize_project(path, "Original", "Original question")
            if version >= 2:
                first = create_strategy(path, "A", "First approach").project.strategies[0]
                second = create_strategy(path, "B", "Keep archived content").project.strategies[-1]
                if version >= 3:
                    remove_strategy(path, second.id)
                if version >= 5:
                    change_stage(path, first.id, "ready")
            raw = json.loads((path / "project.json").read_bytes())
            raw["schema_version"] = version
            raw.pop("desired_outcomes", None)
            raw.pop("paper_requirements", None)
            raw.pop("backend_build_commit", None)  # True legacy files never carried the field.
            if version < 8:
                raw.pop("difficulty", None)
            if version < 9:
                raw.pop("show_advanced_outcome_details", None)
            else:
                raw["show_advanced_outcome_details"] = False
            if version < 6:
                raw.pop("ai_model", None)
                raw.pop("reasoning_effort", None)
            else:
                # The project fixture originates from schema v12, where these
                # historical fields are intentionally absent.
                raw["ai_model"] = "gpt-6.1-sol"
                raw["reasoning_effort"] = "high"
            if version < 4:
                raw.pop("research_mode", None)
                raw.pop("investigation_type", None)
            if version == 1:
                del raw["strategies"]
            if version < 7:
                for strategy in raw.get("strategies", []):
                    strategy.pop("enabled", None)
            if version < 5:
                raw.pop("active_order", None)
                for strategy in raw.get("strategies", []):
                    for key in ("stage", "summary", "provenance"):
                        strategy.pop(key, None)
            if version == 2:
                for strategy in raw["strategies"]:
                    del strategy["removed_at"]
            (path / "project.json").write_text(json.dumps(raw))
            before = (path / "project.json").read_bytes()
            view = inspect_project(path)
            assert (
                view.project.ai_model == "gpt-6.1-sol" and view.project.reasoning_effort == "high"
            )
            assert (
                view.project.difficulty is None
                if version < 8
                else view.project.difficulty is not None
            )
            assert view.project.show_advanced_outcome_details is False
            assert (path / "project.json").read_bytes() == before
            prior = asdict(project_settings(view.project))
            assert edit(path, prior, prior) == view
            assert (path / "project.json").read_bytes() == before
            values = {
                **prior,
                "title": "Renamed",
                "problem": "New question",
                "investigation_type": "mathematical",
                "ai_model": "gpt-6-luna",
                "reasoning_effort": "xhigh",
                "difficulty": "hard",
            }
            result = edit(path, values, prior)
            assert result.path == view.path and result.project.id == view.project.id
            assert result.project.schema_version == max(version, 13)
            assert result.project.difficulty is not None
            assert result.project.difficulty.value == "hard"
            assert result.project.show_advanced_outcome_details is False
            assert result.project.strategies == view.project.strategies
            assert result.project.active_order == view.project.active_order
            assert result.project.events[:-1] == view.project.events
            if result.project.schema_version != version:
                assert (path / f"project.v{version}.json").read_bytes() == before
            project_change = result.project.events[-1].project_change
            assert project_change is not None
            assert asdict(project_change) == {
                "previous": prior,
                "current": {
                    **values,
                    "ai_model": "gpt-6.1-sol",
                    "reasoning_effort": "high",
                    "show_advanced_outcome_details": False,
                },
            }
            assert inspect_project(path) == result
            # Reverse mode as an actual single transaction.
            back = edit(path, {**values, "investigation_type": "default"}, values)
            assert back.project.id == view.project.id
            assert back.project.show_advanced_outcome_details is False
        legacy = root / "unknown-preserved.sigma"
        initialize_project(legacy, "Legacy unknown", "Retain unknown difficulty")
        legacy_raw = json.loads((legacy / "project.json").read_bytes())
        legacy_raw["schema_version"] = 7
        legacy_raw.pop("desired_outcomes", None)
        legacy_raw.pop("paper_requirements", None)
        legacy_raw["ai_model"] = "gpt-6.1-sol"
        legacy_raw["reasoning_effort"] = "high"
        legacy_raw.pop("difficulty")
        legacy_raw.pop("show_advanced_outcome_details", None)
        (legacy / "project.json").write_text(json.dumps(legacy_raw))
        legacy_view = inspect_project(legacy)
        legacy_settings = asdict(project_settings(legacy_view.project))
        renamed = edit(legacy, {**legacy_settings, "title": "Still unknown"}, legacy_settings)
        assert renamed.project.schema_version == 13 and renamed.project.difficulty is None
        assert "difficulty" in json.loads((legacy / "project.json").read_bytes())
        assert inspect_project(legacy).project.difficulty is None
        with TestClient(app) as client:
            exported_legacy = client.get("/api/projects/audit", params={"path": str(legacy)})
            assert exported_legacy.status_code == 200
            assert "difficulty" in exported_legacy.json()["project"]
            report_legacy = client.get(
                "/api/projects/export/report", params={"path": str(legacy), "format": "txt"}
            )
            assert report_legacy.status_code == 200 and "Difficulty:" not in report_legacy.text
        print(
            "PASS v1-v9 no-write/unknown/no-op reads, exact migration backups, stable identity/path/order/archives and auditable edit/reopen"
        )
        path = root / "new.sigma"
        initial = initialize_project(
            path, "Created", "Question", "mathematical", "gpt-6.1-sol", "high"
        )
        rejects(
            lambda: initialize_project(root / "invalid-model.sigma", "Bad", "Question", ai_model="")
        )
        assert not (root / "invalid-model.sigma").exists()
        # Provider and effort IDs in history must not consult a live catalog.
        portable = root / "portable-gemini.sigma"
        original = initialize_project(
            portable,
            "Portable",
            "Provider neutral",
            ai_model="gemini-3.5-flash",
            reasoning_effort="minimal",
        )
        original = create_strategy(
            portable,
            "Idea",
            "Check the boundary",
            provenance=Provenance("vertex", "gemini-retired-model", "minimal"),
        )
        before = asdict(project_settings(original.project))
        changed = edit(portable, {**before, "title": "Portable edited"}, before)
        # Changing legacy default must not invalidate modern audit history.
        with patch.dict("os.environ", {"SIGMA_AI_MODEL": "gpt-6-astra"}):
            reopened = inspect_project(portable)
            assert reopened.project.id == changed.project.id
            assert reopened.project.strategies == original.project.strategies
            prior = asdict(project_settings(reopened.project))
            changed_again = edit(
                portable,
                {**prior, "title": "Portable again", "ai_model": "", "reasoning_effort": ""},
                prior,
            )
            assert inspect_project(portable) == changed_again
            authored = asdict(project_settings(changed_again.project))
            del authored["ai_model"], authored["reasoning_effort"]
            updated = edit(
                portable,
                {
                    **authored,
                    "title": "Portable without catalog",
                    "ai_model": "vendor/retired model",
                    "reasoning_effort": "vendor-specific-effort",
                },
                authored,
            )
            assert updated.project.strategies == original.project.strategies
        assert inspect_project(portable).project.title == "Portable without catalog"
        assert "ai_model" not in json.loads((portable / "project.json").read_text())
        assert initial.project.schema_version == 13
        assert initial.project.difficulty is not None
        assert initial.project.difficulty.value == "medium"
        assert initial.project.show_advanced_outcome_details is False
        sibling = initialize_project(root / "sibling.sigma", "Sibling", "Independent question")
        prior = asdict(project_settings(initial.project))
        for key, bad in (
            ("title", " "),
            ("problem", ""),
            ("title", "x" * 201),
            ("problem", "x" * 20001),
            ("investigation_type", "alien"),
            ("difficulty", "impossible"),
        ):
            rejects(lambda key=key, bad=bad: edit(path, {**prior, key: bad}, prior))
        assert inspect_project(path) == initial
        for failure in ("os.replace", "os.fsync"):
            with patch("sigma.projects." + failure, side_effect=OSError("Injected save failure")):
                rejects(lambda: edit(path, {**prior, "title": "Failed"}, prior))
            assert inspect_project(path) == initial

        def race(title):
            try:
                return edit(path, {**prior, "title": title}, prior)
            except ProjectError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(race, ["Editor one", "Editor two"]))
        assert sum(r is not None for r in results) == 1
        current = inspect_project(path)
        assert len(current.project.events) == 2
        create_strategy(path, "Independent strategy", "No settings conflict")
        values = asdict(project_settings(current.project))
        fresh = edit(path, {**values, "problem": "Concurrent strategy survives"}, values)
        assert len(fresh.project.strategies) == 1
        item = fresh.project.strategies[0]
        change_stage(path, item.id, "exploring")
        edit_strategy(path, item.id, "Edited strategy", "New approach")
        remove_strategy(path, item.id)
        assert inspect_project(path).project.schema_version == 13
        print(
            "PASS explicit model/High creation, field/pair rejection, atomic failures, stale editors and independent strategy changes"
        )
        valid = json.loads((path / "project.json").read_bytes())
        bad = root / "corrupt.sigma"
        bad.mkdir()
        for mutation in (
            lambda d: d.update(title="Unaudited"),
            lambda d: [e for e in d["events"] if e["kind"] == "project.updated"][-1][
                "project_change"
            ]["previous"].update(title="Broken chain"),
            lambda d: d["events"][1]["project_change"]["current"].update(title="Incorrect final"),
            lambda d: d.update(reasoning_effort="invented"),
            lambda d: d.update(difficulty="impossible"),
            lambda d: d.pop("difficulty"),
            lambda d: d.update(extra="unexpected"),
        ):
            raw = json.loads(json.dumps(valid))
            mutation(raw)
            (bad / "project.json").write_text(json.dumps(raw))
            rejects(lambda: inspect_project(bad))
        with TestClient(app) as client:
            expected = asdict(project_settings(inspect_project(path).project))
            body = {"path": str(path), **expected, "title": "API name", "expected": expected}
            rejected = client.post("/api/projects/update", json={**body, "difficulty": "trivial"})
            assert rejected.status_code == 400, rejected.text
            response = client.post("/api/projects/update", json=body)
            assert response.status_code == 200, response.text
            assert response.json()["project"]["difficulty"] == "medium"
            # Outcome presentation is a per-user preference, not project data.
            preference_settings = client.get("/api/user-preferences/research-settings")
            assert preference_settings.status_code == 200
            preference_payload = preference_settings.json()
            preference_response = client.put(
                "/api/user-preferences/research-settings",
                json={**preference_payload, "show_advanced_outcome_details": True},
            )
            assert preference_response.status_code == 200, preference_response.text
            assert preference_response.json()["show_advanced_outcome_details"] is True
            assert inspect_project(path).project.show_advanced_outcome_details is False
            assert "show_advanced_outcome_details" not in json.loads(
                (Path(path) / "project.json").read_bytes()
            )
            assert client.post("/api/projects/update", json=body).status_code == 400
            exported = client.get("/api/projects/audit", params={"path": str(path)})
            assert exported.status_code == 200
            assert exported.json()["project"]["difficulty"] == "medium"
            assert "show_advanced_outcome_details" not in exported.json()["project"]
            report = client.get(
                "/api/projects/export/report", params={"path": str(path), "format": "txt"}
            )
            assert report.status_code == 200 and "Difficulty: Medium" in report.text
            assert (
                client.post("/api/projects/update", json={**body, "id": "new-guid"}).status_code
                == 422
            )
            limits_url = "/api/projects/research-limits"
            defaults = client.get(limits_url, params={"path": str(path)}).json()
            default_turn_limit = preference_response.json()["default_turn_limit"]
            assert defaults == {
                **research_sessions.NEW_DEFAULT_LIMITS,
                "max_concurrent_sessions": "1",
                "default_turn_limit": default_turn_limit,
            }
            assert defaults["research_rounds"] == 3
            assert defaults["model_calls"] == 18
            assert defaults["session_duration_minutes"] == 60
            assert defaults["output_tokens_per_call"] == 4000
            changed_limits = {
                **research_sessions.DEFAULT_LIMITS,
                "max_concurrent_sessions": "1",
                "research_rounds": 2,
                "model_calls": 4,
            }
            saved_limits = client.put(limits_url, json={"path": str(path), **changed_limits})
            assert saved_limits.status_code == 200 and saved_limits.json() == changed_limits
            assert client.get(limits_url, params={"path": str(path)}).json() == {
                **research_sessions.NEW_DEFAULT_LIMITS,
                "max_concurrent_sessions": "1",
                "default_turn_limit": default_turn_limit,
            }
            # The compatibility preview uses v2 defaults for legacy v1 settings.
            assert research_sessions.get_limits(str(path)) == {
                **changed_limits,
                "max_concurrent_sessions": 1,
            }
            assert (
                client.put(
                    limits_url, json={"path": str(path), **changed_limits, "model_calls": 1}
                ).status_code
                == 422
            )
            three_turns = client.put(
                limits_url, json={"path": str(path), **changed_limits, "model_calls": 3}
            )
            assert three_turns.status_code == 200
            assert three_turns.json()["model_calls"] == 3
            for invalid in (
                {**changed_limits, "research_rounds": 61, "model_calls": 30},
                {**changed_limits, "model_calls": 121},
                {**changed_limits, "session_duration_minutes": 7 * 24 * 60 + 1},
                {**changed_limits, "output_tokens_per_call": 20001},
                {**changed_limits, "maximum_estimated_cost_usd": 0.001},
            ):
                assert (
                    client.put(limits_url, json={"path": str(path), **invalid}).status_code == 422
                )
            for invalid_concurrency in (0, "0", "-1", "1.5", "not-a-number", "5", 5):
                assert (
                    client.put(
                        limits_url,
                        json={
                            "path": str(path),
                            **changed_limits,
                            "max_concurrent_sessions": invalid_concurrency,
                        },
                    ).status_code
                    == 400
                )
            arbitrary_positive = "9" * 100
            unlimited_range = client.put(
                limits_url,
                json={
                    "path": str(path),
                    **changed_limits,
                    "max_concurrent_sessions": arbitrary_positive,
                },
            )
            assert unlimited_range.status_code == 400
            numeric_limit = client.put(
                limits_url,
                json={"path": str(path), **changed_limits, "max_concurrent_sessions": 4},
            )
            assert numeric_limit.status_code == 200
            assert numeric_limit.json()["max_concurrent_sessions"] == "4"
            unlimited_duration = client.put(
                limits_url,
                json={"path": str(path), **changed_limits, "session_duration_minutes": None},
            )
            assert unlimited_duration.status_code == 200, unlimited_duration.text
            assert unlimited_duration.json()["session_duration_minutes"] is None
            assert (
                client.get(limits_url, params={"path": str(path)}).json()[
                    "session_duration_minutes"
                ]
                is None
            )
            assert research_sessions.get_limits(str(path))["session_duration_minutes"] is None
            finite_again = client.put(
                limits_url,
                json={"path": str(path), **changed_limits, "session_duration_minutes": 60},
            )
            assert finite_again.status_code == 200, finite_again.text
            assert finite_again.json()["session_duration_minutes"] == 60
            assert research_sessions.get_limits(str(sibling.path)) == research_sessions.get_limits(
                str(path)
            )
        expected = asdict(project_settings(inspect_project(path).project))
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "sigma.cli",
                "edit-project",
                str(path),
                "--title",
                "CLI name",
                "--problem",
                "CLI question",
                "--research-mode",
                "default",
                "--model",
                "gpt-6-astra",
                "--thinking",
                "high",
                "--expected",
                json.dumps(expected),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert inspect_project(path).project.id == initial.project.id
        print(
            "PASS strict project audit corruption rejection and consistent API/CLI update/conflict behavior"
        )
        check_unattended_execution(root, path, Path(sibling.path))
        check_section_layout_preference(root, path, Path(sibling.path))
        from progress_notifications import main as check_progress_notifications

        check_progress_notifications()


if __name__ == "__main__":
    main()
