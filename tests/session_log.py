"""Regression checks for the append-only diagnostic session log."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from sigma import session_log


def test_session_log_frames_preserve_multiline_content_and_recover_tail(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    project_file = tmp_path / "project.json"
    project_file.touch()
    root = tmp_path / "logs"
    with (
        patch.object(session_log, "_root", lambda _: root),
        patch.object(session_log, "project_path", lambda _: project_file),
    ):
        _verify_round_trip_and_recovery(project_file)


def _verify_round_trip_and_recovery(project_file: Path) -> None:
    session = {
        "project_id": "a12ca401-2210-4c88-8fe6-84a33b1e5eea",
        "id": "d0231c99-5425-4a20-8ff2-fc52c1800b8c",
        "session_number": 1,
        "project_title": "Xenopus Tadpoles",
    }
    content = "Heading\n```python\nprint('nested')\n```\n## Another heading"
    session_log.append(
        str(project_file),
        session,
        {
            "type": "provider_request",
            "request_id": "call-1",
            "request": {"input": content, "Authorization": "Bearer secret"},
        },
    )
    session_log.flush()
    target = session_log.log_path(str(project_file), session["project_id"], session["id"])
    session_log.append(
        str(project_file),
        session,
        {
            "type": "provider_failure",
            "message": "Bearer supersecret api_key=othersecret sk-0123456789abcdefghijklmnop",
        },
    )
    session_log.flush()
    all_bytes = target.read_bytes()
    assert b"supersecret" not in all_bytes and b"othersecret" not in all_bytes
    assert b"sk-0123456789abcdefghijklmnop" not in all_bytes
    original = target.read_bytes()
    events, _offset = session_log._frames(target)
    assert events[0]["request"]["input"] == content
    assert events[0]["request"]["Authorization"] == "[REDACTED]"
    restart = subprocess.run(
        [
            sys.executable,
            "-c",
            "from sigma.session_log import _frames; import sys; print(len(_frames(__import__('pathlib').Path(sys.argv[1]))[0]))",
            str(target),
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=True,
    )
    assert restart.stdout.strip() == "2"
    with target.open("ab") as stream:
        stream.write(b"\n<!-- SIGMA_EVENT 55 -->\n{truncated")
    recovered, recovered_offset = session_log._frames(target, repair=True)
    assert recovered == events
    assert recovered_offset == len(target.read_bytes())
    assert target.read_bytes().startswith(original)
    interrupted = target.read_bytes()
    restart_partial = subprocess.run(
        [
            sys.executable,
            "-c",
            "from sigma.session_log import _frames; from pathlib import Path; import sys; p=Path(sys.argv[1]); print(len(_frames(p, repair=True)[0]))",
            str(target),
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        check=True,
    )
    assert restart_partial.stdout.strip() == "2"
    assert target.read_bytes() == interrupted
    torn_bytes = target.read_bytes()[len(original) :]
    session_log.append(str(project_file), session, {"type": "event", "message": "after recovery"})
    session_log.flush()
    final_bytes = target.read_bytes()
    assert final_bytes.startswith(original + torn_bytes)
    recovered_again, _ = session_log._frames(target)
    assert [row.get("message") for row in recovered_again if row["type"] == "event"] == [
        "after recovery"
    ]


def test_session_log_concurrent_appends_are_serialized_and_append_only(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    project_file = tmp_path / "project.json"
    project_file.touch()
    with (
        patch.object(session_log, "_root", lambda _: tmp_path / "logs"),
        patch.object(session_log, "project_path", lambda _: project_file),
    ):
        _verify_concurrent_appends(project_file)


def _verify_concurrent_appends(project_file: Path) -> None:
    session = {
        "project_id": "a12ca401-2210-4c88-8fe6-84a33b1e5eea",
        "id": "d0231c99-5425-4a20-8ff2-fc52c1800b8c",
        "session_number": 3,
        "project_title": "Maximum Regions Formed by Lines",
    }
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(
            pool.map(
                lambda i: session_log.append(
                    str(project_file), session, {"type": "event", "message": f"event-{i}"}
                ),
                range(24),
            )
        )
    session_log.flush()
    target = session_log.log_path(str(project_file), session["project_id"], session["id"])
    before = target.read_bytes()
    session_log.append(str(project_file), session, {"type": "event", "message": "later"})
    session_log.flush()
    after = target.read_bytes()
    assert after.startswith(before)
    events, _ = session_log._frames(target)
    assert [event["seq"] for event in events] == list(range(1, 26))
    assert {event["message"] for event in events[:-1]} == {f"event-{i}" for i in range(24)}
    prior_offset = len(before)
    incremental, cursor = session_log._frames(target, start_offset=prior_offset)
    assert [event["message"] for event in incremental] == ["later"]
    assert cursor == len(after)


def test_session_log_event_json_is_valid_for_multiline_and_markdown(tmp_path: Path):
    target = tmp_path / "trace.md"
    target.write_text("# Trace\n", encoding="utf-8")
    event = {"seq": 1, "type": "response", "response": "# heading\n```\nbody\n```"}
    session_log._append_frame(target, event)
    parsed, _ = session_log._frames(target)
    assert parsed == [json.loads(json.dumps(event))]


def test_readable_markdown_pairs_provider_traffic_and_keeps_canonical_json(tmp_path: Path):
    target = tmp_path / "readable.md"
    target.write_text("# Project, Session 4\n", encoding="utf-8")
    request = {
        "seq": 1,
        "type": "provider_request",
        "timestamp": "2026-10-29T12:00:00+00:00",
        "request_id": "call-4",
        "role": "investigator",
        "round": 2,
        "turn": 4,
        "provider": "fixture",
        "model": "fixture-model",
        "request": {
            "instructions": "Investigate the saved project.\nKeep multiline context.\n<!-- SIGMA_JSON 1 -->",
            "input": [{"role": "user", "content": "Explain $x_4$."}],
        },
    }
    response = {
        "seq": 2,
        "type": "provider_response",
        "timestamp": "2026-10-29T12:00:01+00:00",
        "request_id": "call-4",
        "role": "investigator",
        "duration_seconds": 1.2,
        "response_wire": "raw-wire-content-" * 1000,
        "estimated_cost_usd": 0.001,
        "usage": {"input_tokens": 12, "output_tokens": 8},
        "response": {
            "output": [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(
                                {
                                    "claim": "The recurrence is:\n\n\\[\na_n = a_{n-1}+1",
                                    "method": "Test the boundary. A raw $ total is $5.",
                                }
                            ),
                        }
                    ],
                }
            ]
        },
    }
    session_log._append_frame(target, request, session_log._event_markdown(request, []))
    session_log._append_frame(target, response, session_log._event_markdown(response, [request]))
    events, _ = session_log._frames(target)
    assert events == [request, response]
    source = target.read_text(encoding="utf-8")
    assert "<!-- SIGMA_JSON 1 -->" not in source
    assert "&lt;!-- SIGMA_JSON 1 -->" in source
    assert source.count("Request + response") == 1
    assert "#### Actual request" in source and "#### Provider response" in source
    assert "## Canonical" not in source
    assert "Canonical structured event data (JSON)" in source
    assert '```json\n{\n  "seq": 1' in source
    assert "\\\\[" in source  # The unterminated legacy opener is literal-safe.
    assert "raw-wire-content-" in source
    exported = session_log.markdown_export(events, {"number": 4}, "Project Name")
    assert exported.startswith("# Project Name, Session 4")
    assert exported.count("Request + response") == 1
    assert "## Canonical event records" in exported
    assert "The recurrence is:\n\n$$" in exported and "$a_n" not in exported
    assert r"raw \$ total is \$5" in exported
    assert "raw-wire-content-" not in exported
    assert "17000 characters retained" in exported
    assert max(map(len, exported.splitlines())) < 1000


def test_saved_gemini_token_evidence_handles_incomplete_and_unknown_attempts() -> None:
    session = {
        "number": 8,
        "output_token_limit": 4000,
        "steps": [
            {
                "role": "investigator",
                "cycle": 1,
                "status": "completed",
                "inference_observation": {
                    "provider": "vertex",
                    "model": "gemini-4-neon",
                    "receipt_state": "terminal",
                    "terminal_reason": "STOP",
                    "usage": {
                        "input_tokens": 1000,
                        "output_tokens": 3500,
                        "reasoning_output_tokens": 3100,
                        "invalid": False,
                    },
                },
            },
            {
                "role": "skeptic",
                "cycle": 1,
                "status": "incomplete",
                "inference_observation": {
                    "provider": "vertex",
                    "model": "gemini-4-neon",
                    "receipt_state": "terminal",
                    "terminal_reason": "MAX_TOKENS",
                    "usage": {
                        "input_tokens": 1900,
                        "output_tokens": 4000,
                        "reasoning_output_tokens": 3950,
                        "invalid": False,
                    },
                },
            },
            {
                "role": "skeptic",
                "cycle": 2,
                "status": "interrupted",
                "inference_observation": {
                    "provider": "vertex",
                    "model": "gemini-4-neon",
                    "receipt_state": "unknown",
                    "terminal_reason": None,
                    "usage": {"input_tokens": None, "output_tokens": None, "invalid": True},
                },
            },
            {
                "role": "skeptic",
                "cycle": 3,
                "status": "failed",
                "inference_observation": {
                    "provider": "vertex",
                    "model": "gemini-4-neon\nSECRET",
                    "receipt_state": "terminal",
                    "terminal_reason": "POTENTIALLY_PRIVATE",
                    "usage": {},
                },
            },
            {
                "role": "skeptic",
                "cycle": 4,
                "inference_observation": {"provider": "openai", "usage": {}},
            },
        ],
    }
    exported = session_log.markdown_export([], session, "Research")
    assert "## Gemini token evidence (saved attempts)" in exported
    assert "Session output-token setting at export: 4,000" in exported
    assert "historical per-attempt wire cap is not established" in exported
    assert (
        "| 1 / investigator | gemini-4-neon | completed | terminal / STOP | 1,000 | 3,500 | 3,100 | 400 | unverified |"
        in exported
    )
    assert (
        "| 1 / skeptic | gemini-4-neon | incomplete | terminal / MAX_TOKENS | 1,900 | 4,000 | 3,950 | 50 | unverified |"
        in exported
    )
    assert (
        "| 2 / skeptic | gemini-4-neon | interrupted | unknown / other/unknown | unknown | unknown | unknown | unknown | invalid |"
        in exported
    )
    assert "SECRET" not in exported
    assert "POTENTIALLY_PRIVATE" not in exported
    assert "## Gemini token evidence" not in session_log.markdown_export(
        [], {"number": 1}, "No Gemini"
    )


def test_legacy_and_markdown_frames_can_be_read_from_the_same_append_only_file(tmp_path: Path):
    target = tmp_path / "mixed.md"
    target.write_text("# Existing log\n", encoding="utf-8")
    legacy = {"seq": 1, "type": "session_event", "message": "legacy frame"}
    current = {"seq": 2, "type": "session_event", "message": "readable frame"}
    session_log._append_frame(target, legacy)
    session_log._append_frame(target, current, session_log._event_markdown(current, [legacy]))
    events, _ = session_log._frames(target)
    assert events == [legacy, current]


def test_session_log_short_name_is_stable_and_delete_scoped(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    project_file = tmp_path / "project.json"
    project_file.touch()
    with (
        patch.object(session_log, "_root", lambda _: tmp_path / "logs"),
        patch.object(session_log, "project_path", lambda _: project_file),
    ):
        first_project = "a12ca401-2210-4c88-8fe6-84a33b1e5eea"
        second_project = "b12ca401-2210-4c88-8fe6-84a33b1e5eea"
        first_session = "d0231c99-5425-4a20-8ff2-fc52c1800b8c"
        second_session = "e0231c99-5425-4a20-8ff2-fc52c1800b8c"
        title = "Why do Xenopus tadpoles temporarily lose tail regeneration?"
        claim = "The evidence suggests Xenopus tadpoles can regenerate a tail after injury."
        first_name = session_log.subject_name_from_context(
            title,
            title,
            claim,
        )
        assert first_name == "Xenopus Tadpoles"
        session_log.record_ai_name(str(project_file), first_project, title, title, claim)
        session_log.flush()
        assert session_log._short_name(project_file, first_project) == "Xenopus Tadpoles"
        session_log.record_ai_name(
            str(project_file),
            first_project,
            title,
            title,
            "Xenopus tadpoles temporarily lose tail regeneration during early development.",
        )
        session_log.flush()
        assert session_log._short_name(project_file, first_project) == "Xenopus Tadpoles"
        assert (
            session_log.subject_name_from_context(
                "Does the harmonic series converge?",
                "Does the harmonic series converge?",
                "Evidence suggests that the harmonic series diverges.",
            )
            == "Harmonic Series"
        )
        assert (
            session_log.subject_name_from_context(
                "How can neighborhood libraries reduce social isolation for older adults?",
                "How can neighborhood libraries reduce social isolation for older adults?",
                "Results indicate neighborhood libraries can reduce isolation among older adults.",
            )
            == "Neighborhood Libraries"
        )
        assert (
            session_log.fallback_project_name(
                "Why do Xenopus tadpoles temporarily lose tail regeneration?"
            )
            == "Xenopus Tadpoles"
        )
        assert (
            session_log.fallback_project_name("Does the harmonic series converge?")
            == "Harmonic Series"
        )
        assert (
            session_log.fallback_project_name(
                "How can neighborhood libraries reduce social isolation for older adults?"
            )
            == "Neighborhood Libraries"
        )
        assert (
            session_log.subject_name_from_context(
                "Does the harmonic series converge?",
                "",
                "Evidence suggests the claim is unsupported.",
            )
            is None
        )
        assert session_log._short_name(project_file, second_project) == "Research Project"
        for project_id, session_id, name in (
            (first_project, first_session, "Xenopus Tadpoles"),
            (first_project, second_session, "Xenopus Tadpoles"),
            (second_project, "f0231c99-5425-4a20-8ff2-fc52c1800b8c", "Line Arrangement"),
        ):
            session_log.append(
                str(project_file),
                {
                    "project_id": project_id,
                    "id": session_id,
                    "session_number": 1,
                    "project_title": name,
                },
                {"type": "session_event", "message": "started"},
            )
        session_log.flush()
        assert session_log._short_name(project_file, first_project) == first_name
        session_log.delete_session(str(project_file), first_project, first_session)
        session_log.flush()
        assert not session_log.log_path(str(project_file), first_project, first_session).exists()
        session_log.delete_project(first_project, project_file)
        assert not (tmp_path / "logs" / first_project).exists()
        assert session_log.log_path(
            str(project_file), second_project, "f0231c99-5425-4a20-8ff2-fc52c1800b8c"
        ).exists()


def test_save_copy_repairs_only_legacy_short_name_permissions(tmp_path: Path) -> None:
    from sigma.project_copy_logs import clone_project_logs
    from sigma.projects import ProjectError

    tmp_path.mkdir(parents=True, exist_ok=True)
    source = tmp_path / "source.json"
    destination = tmp_path / "copy.json"
    source.touch()
    destination.touch()
    root = tmp_path / "logs"
    project_id = "a12ca401-2210-4c88-8fe6-84a33b1e5eea"
    copied_id = "b12ca401-2210-4c88-8fe6-84a33b1e5eea"
    session_id = "d0231c99-5425-4a20-8ff2-fc52c1800b8c"
    copied_session = "e0231c99-5425-4a20-8ff2-fc52c1800b8c"
    with patch.object(session_log, "_root", lambda _: root):
        previous_umask = os.umask(0o022)
        try:
            session_log._save_short_name(source, project_id, "ONP")
        finally:
            os.umask(previous_umask)
        name = root / project_id / ".short-name"
        assert name.stat().st_mode & 0o777 == 0o600
        log = root / project_id / f"{session_id}.md"
        session_log._ensure(log, project_id, session_id, 3)
        event = {"seq": 1, "type": "session_event", "message": "saved research"}
        session_log._append_frame(log, event)
        name.chmod(0o644)  # Reproduce a legacy write under umask 022.
        assert clone_project_logs(
            source,
            destination,
            project_id,
            copied_id,
            {session_id: copied_session},
            {session_id: 3},
        )
        copied_name = root / copied_id / ".short-name"
        assert name.stat().st_mode & 0o777 == 0o600
        assert copied_name.stat().st_mode & 0o777 == 0o600
        assert copied_name.read_text(encoding="utf-8") == "ONP\n"
        copied_log = root / copied_id / f"{copied_session}.md"
        assert session_log._frames(copied_log)[0] == [event]

        rejected_id = "c12ca401-2210-4c88-8fe6-84a33b1e5eea"

        def reject_copy():
            try:
                clone_project_logs(
                    source,
                    destination,
                    project_id,
                    rejected_id,
                    {session_id: copied_session},
                    {session_id: 3},
                )
            except ProjectError:
                pass
            else:
                raise AssertionError("Unsafe diagnostic member was accepted")
            assert not (root / rejected_id).exists()

        log.chmod(0o644)
        reject_copy()
        assert log.stat().st_mode & 0o777 == 0o644
        log.chmod(0o600)
        name.chmod(0o664)
        reject_copy()
        assert name.stat().st_mode & 0o777 == 0o664
        name.chmod(0o600)
        alias = tmp_path / "outside-name"
        os.link(name, alias)
        reject_copy()
        alias.unlink()
        name.unlink()
        alias.write_text("external metadata", encoding="utf-8")
        name.symlink_to(alias)
        reject_copy()
        assert alias.read_text(encoding="utf-8") == "external metadata"


def test_session_log_failure_is_best_effort(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    project_file = tmp_path / "project.json"
    project_file.touch()
    with (
        patch.object(session_log, "_root", lambda _: tmp_path / "logs"),
        patch.object(session_log, "project_path", lambda _: project_file),
        patch.object(session_log, "_append_frame", side_effect=OSError("disk unavailable")),
    ):
        session_log.append(
            str(project_file),
            {
                "project_id": "a12ca401-2210-4c88-8fe6-84a33b1e5eea",
                "id": "d0231c99-5425-4a20-8ff2-fc52c1800b8c",
                "session_number": 1,
                "project_title": "Fixture",
            },
            {"type": "session_event", "message": "research must continue"},
        )
        session_log.flush()


def test_slow_storage_does_not_block_research_caller_and_keeps_order(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    project_file = tmp_path / "project.json"
    project_file.touch()
    entered = threading.Event()
    release = threading.Event()
    original_append = session_log._append_frame

    def slow_append(path, value, markdown=""):
        if value.get("type") == "event":
            entered.set()
            release.wait(timeout=3)
        original_append(path, value, markdown)

    with (
        patch.object(session_log, "_root", lambda _: tmp_path / "slow-logs"),
        patch.object(session_log, "_append_frame", side_effect=slow_append),
    ):
        session = {
            "project_id": "a12ca401-2210-4c88-8fe6-84a33b1e5eea",
            "id": "d0231c99-5425-4a20-8ff2-fc52c1800b8c",
            "session_number": 1,
        }
        start = time.monotonic()
        session_log.append(str(project_file), session, {"type": "event", "message": "first"})
        assert time.monotonic() - start < 0.15
        assert entered.wait(timeout=1)
        session_log.append(str(project_file), session, {"type": "event", "message": "second"})
        release.set()
        session_log.flush()
        target = session_log.log_path(str(project_file), session["project_id"], session["id"])
        events, _ = session_log._frames(target)
        assert [item["message"] for item in events if item["type"] == "event"] == [
            "first",
            "second",
        ]


def test_delayed_session_a_write_does_not_block_session_b_read(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    project_file = tmp_path / "project.json"
    project_file.touch()
    root = tmp_path / "logs"
    entered_a, written_b, release_a = threading.Event(), threading.Event(), threading.Event()
    original_append = session_log._append_frame
    project_id = "a12ca401-2210-4c88-8fe6-84a33b1e5eea"
    session_a = "d0231c99-5425-4a20-8ff2-fc52c1800b8c"
    session_b = "e0231c99-5425-4a20-8ff2-fc52c1800b8c"

    def delayed(path, value, markdown=""):
        if value.get("message") == "slow A":
            entered_a.set()
            assert release_a.wait(3)
        original_append(path, value, markdown)
        if value.get("message") == "ready B":
            written_b.set()

    view = SimpleNamespace(
        project=SimpleNamespace(
            id=project_id, title="Session Isolation", problem="Session isolation"
        )
    )
    with (
        patch.object(session_log, "_root", lambda _: root),
        patch.object(session_log, "_append_frame", side_effect=delayed),
        patch.object(session_log, "inspect_project", return_value=view),
        patch.object(session_log, "project_path", return_value=project_file),
        patch(
            "sigma.research_sessions.get_session",
            side_effect=lambda _path, sid: {"id": sid, "session_number": 2, "status": "running"},
        ),
    ):
        session_log.append(
            str(project_file),
            {"project_id": project_id, "id": session_a, "session_number": 1},
            {"type": "event", "message": "slow A"},
        )
        assert entered_a.wait(1)
        session_log.append(
            str(project_file),
            {"project_id": project_id, "id": session_b, "session_number": 2},
            {"type": "event", "message": "ready B"},
        )
        assert written_b.wait(1)
        start = time.monotonic()
        data = session_log.read(str(project_file), session_b)
        assert time.monotonic() - start < 0.5
        assert [event["message"] for event in data["events"] if event.get("type") == "event"] == [
            "ready B"
        ]
        assert not release_a.is_set()
        release_a.set()
        session_log.flush()


def test_project_deletion_waits_for_read_and_cleans_logs(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    project_file = tmp_path / "project.json"
    project_file.touch()
    root = tmp_path / "logs"
    project_id = "a12ca401-2210-4c88-8fe6-84a33b1e5eea"
    session_id = "d0231c99-5425-4a20-8ff2-fc52c1800b8c"
    session = {"project_id": project_id, "id": session_id, "session_number": 1}
    view = SimpleNamespace(
        project=SimpleNamespace(id=project_id, title="Read Delete", problem="Read Delete")
    )
    with patch.object(session_log, "_root", lambda _: root):
        session_log.append(str(project_file), session, {"type": "event", "message": "saved"})
        session_log.flush()
    entered, release = threading.Event(), threading.Event()
    original_frames = session_log._frames

    def delayed_frames(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return original_frames(*args, **kwargs)

    with (
        patch.object(session_log, "_root", lambda _: root),
        patch.object(session_log, "_frames", side_effect=delayed_frames),
        patch.object(session_log, "inspect_project", return_value=view),
        patch.object(session_log, "project_path", return_value=project_file),
        patch("sigma.research_sessions.get_session", return_value=session),
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        reader = pool.submit(session_log.read, str(project_file), session_id)
        assert entered.wait(1)
        deletion = pool.submit(session_log.delete_project, project_id, project_file)
        time.sleep(0.05)
        assert not deletion.done()
        release.set()
        assert reader.result(timeout=2)["events"]
        deletion.result(timeout=2)
    assert not (root / project_id).exists()


def test_session_log_filename_short_name_fallback_and_sanitization() -> None:
    assert (
        session_log.export_filename("Xenopus Tadpoles", "Very Long Project Title", 12)
        == "Xenopus_Tadpoles.session_12.md"
    )
    assert (
        session_log.export_filename(None, "Warp Drive Design", 3)
        == "Warp_Drive_Design.session_3.md"
    )
    assert (
        session_log.export_filename("", "Nonconsecutive Subset Sums", 54)
        == "Nonconsecutive_Subset_Sums.session_54.md"
    )
    assert (
        session_log.export_filename(r"../COM1:\\bad?/..", "Ignored", 2) == "COM1_bad.session_2.md"
    )
    assert session_log.export_filename("CON", "Ignored", 1) == "CON_project.session_1.md"
    assert session_log.export_filename("Étude / 数学", "Ignored", 9) == "Étude_数学.session_9.md"
    assert session_log.export_filename("..//", "??", 7) == "project.session_7.md"


def test_saved_reference_diagnostics_and_markdown_export() -> None:
    excerpt = "A frozen exact methodology excerpt for scientific inquiry."
    digest = hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
    snapshot = {
        "sha256": "frozen-source-checksum",
        "sources": [
            {
                "id": "one",
                "title": "Methodology One",
                "url": "https://example.org/one",
                "retrieval": {
                    "status": "retrieved",
                    "excerpt": excerpt,
                    "excerpt_sha256": digest,
                    "content_sha256": "original-document-hash",
                },
            },
            {
                "id": "two",
                "title": "Methodology Two",
                "url": "https://example.org/two",
                "retrieval": {"status": "unavailable", "reason": "http_403", "excerpt": None},
            },
            {
                "id": "three",
                "title": "Methodology Three",
                "url": "https://example.org/three",
                "retrieval": {
                    "status": "retrieved",
                    "excerpt": excerpt,
                    "excerpt_sha256": "tampered-hash",
                    "content_sha256": "saved-document-hash",
                },
            },
        ],
    }
    record = {
        "research_method_sources": snapshot,
        "reference_compilation": {
            "status": "fallback",
            "source_sha256": "frozen-source-checksum",
            "reason": "Compiler rejected after bounded attempts.",
            "attempts": [
                {
                    "number": 1,
                    "status": "rejected",
                    "provider_http_status": 429,
                    "provider_error_code": "rate_limit_exceeded",
                    "retry_decision": "retry",
                    "usage_status": "rejected",
                },
                {
                    "number": 2,
                    "status": "not_dispatched",
                    "retry_decision": "budget_exhausted",
                    "usage_status": "not_dispatched",
                },
            ],
        },
        "calls_used": 1,
        "strategy_ids": ["one"],
    }
    summary = session_log.reference_preparation_summary(record)
    assert summary["selected_count"] == 3
    assert summary["verified_count"] == 1
    assert summary["references"][0]["excerpt_integrity"] is True
    assert summary["references"][1]["http_status"] == 403
    assert summary["references"][1]["retrieval_status"] == "unavailable"
    assert summary["references"][2]["excerpt_integrity"] is False
    assert summary["compiler"]["status"] == "fallback"
    assert summary["compiler"]["attempt_count"] == 1
    assert summary["compiler"]["attempts"][1]["status"] == "not_dispatched"
    assert summary["compiler"]["retrieved_excerpts_used"] == "unknown/not recorded"
    assert "fallback" in summary["guidance_disposition"]
    exported = session_log.markdown_export(
        [{"seq": 1, "type": "session_event", "message": "call ongoing"}],
        {"number": 12},
        "Project",
        summary,
    )
    assert "## Research-reference preparation" in exported
    assert "Methodology Two — https://example.org/two" in exported
    assert "HTTP: 403" in exported
    assert "Compilation degraded" in exported
    assert "unknown/not recorded" in exported
    assert "## Canonical event records" in exported
    assert session_log.reference_preparation_summary({})["selected_count"] is None
    assert excerpt not in exported  # No full frozen excerpts duplicated in downloads.
    record["reference_compilation"] = {
        "status": "completed",
        "source_sha256": "frozen-source-checksum",
        "attempts": [{"number": 1, "status": "completed", "retry_decision": "completed"}],
    }
    completed = session_log.reference_preparation_summary(record)
    assert completed["compiler"]["attempt_count"] == 1
    assert "Compiled guidance available" in completed["guidance_disposition"]
    assert "unknown/not recorded" in completed["guidance_disposition"]
    record["reference_compilation"]["status"] = "pending"
    pending = session_log.reference_preparation_summary(record)
    assert pending["compiler"]["status"] == "pending"
    assert "pending" in pending["guidance_disposition"]


def test_session_log_download_route_content_and_name() -> None:
    from sigma import api

    record = {
        "events": [{"seq": 1, "type": "session_event", "message": "still recording"}],
        "session": {"number": 7, "status": "running"},
        "project_title": "A Long Project / Name",
        "saved_short_name": "Tadpole Research",
        "reference_preparation": session_log.reference_preparation_summary({}),
    }
    with patch.object(api.session_log, "read", return_value=record):
        active = api.research_session_log_download_view("test-session-id", "/fixture")
    assert 'filename="Tadpole_Research.session_7.md"' in active.headers["content-disposition"]
    assert active.media_type is not None and active.media_type.startswith("text/markdown")
    assert b"## Research-reference preparation" in active.body
    assert b"still recording" in active.body
    record["session"]["status"] = "completed"
    with patch.object(api.session_log, "read", return_value=record):
        completed = api.research_session_log_download_view("test-session-id", "/fixture")
    assert active.headers["content-disposition"] == completed.headers["content-disposition"]
    assert active.body != completed.body
    assert b"## Final saved session status" not in active.body
    assert b"## Final saved session status" in completed.body
    assert b"Status: completed" in completed.body
    assert b"still recording" in active.body and b"still recording" in completed.body
    record["saved_short_name"] = None
    with patch.object(api.session_log, "read", return_value=record):
        fallback = api.research_session_log_download_view("test-session-id", "/fixture")
    assert 'filename="A_Long_Project_Name.session_7.md"' in fallback.headers["content-disposition"]


def test_project_session_log_exports_latest_and_all() -> None:
    from io import BytesIO
    from zipfile import ZipFile

    from sigma import api

    older = "11000000-0000-4000-8000-000000000001"
    newer = "22000000-0000-4000-8000-000000000002"
    # The older session was resumed more recently; creation order still wins.
    sessions = [
        {"id": newer, "session_number": 9, "updated_at": "2026-11-18"},
        {"id": older, "session_number": 2, "updated_at": "2026-11-19"},
    ]
    records = {
        older: {
            "events": [{"seq": 1, "type": "session_event", "message": "older diagnostic"}],
            "session": {"number": 2, "status": "stopped"},
            "project_title": "Test",
            "saved_short_name": "Test",
            "reference_preparation": session_log.reference_preparation_summary({}),
        },
        newer: {
            "events": [{"seq": 1, "type": "session_event", "message": "newer diagnostic"}],
            "session": {"number": 9, "status": "completed"},
            "project_title": "Test",
            "saved_short_name": "Test",
            "reference_preparation": session_log.reference_preparation_summary({}),
        },
    }

    def read(_path: str, session_id: str, _after: int = 0) -> dict:
        return records[session_id]

    with (
        patch.object(api, "inspect_project"),
        patch.object(api.research_sessions, "list_sessions", return_value=sessions),
        patch.object(api.session_log, "read", side_effect=read),
        patch.object(api.project_diagnostics, "read", return_value=[]),
    ):
        latest = api.export_project_session_logs("/fixture", "latest")
        assert latest.media_type == "text/markdown; charset=utf-8"
        assert 'filename="Test.session_9.md"' in latest.headers["content-disposition"]
        assert b"newer diagnostic" in latest.body
        assert b"older diagnostic" not in latest.body

        all_logs = api.export_project_session_logs("/fixture", "all")
        assert all_logs.media_type == "application/zip"
        with ZipFile(BytesIO(all_logs.body)) as archive:
            names = archive.namelist()
            assert len(names) == 2
            assert len(set(names)) == 2
            assert all(name.endswith(".md") for name in names)
            assert any("older diagnostic" in archive.read(name).decode() for name in names)
            assert any("newer diagnostic" in archive.read(name).decode() for name in names)


def test_session_status_and_correlated_errors_match_export() -> None:
    from sigma import api

    session_id = "a12ca401-2210-4c88-8fe6-84a33b1e5eea"
    stop_reason = "Context limit: 256000 bytes; no provider call was made."
    record = {
        "events": [{"seq": 1, "type": "session_event", "message": stop_reason}],
        "session": {
            "id": session_id,
            "number": 3,
            "status": "stopped",
            "current_action": "Context assembly blocked",
            "termination_reason_code": "mandatory_context_exceeded",
            "reason": stop_reason,
        },
        "project_title": "Crucible",
        "saved_short_name": "Crucible",
        "reference_preparation": session_log.reference_preparation_summary({}),
    }
    diagnostics = [
        {
            "id": "a",
            "timestamp": "2026-11-03T00:00:00Z",
            "code": "context_limit",
            "message": stop_reason,
            "session_id": session_id,
        },
        {
            "id": "b",
            "timestamp": "2026-11-03T00:00:01Z",
            "code": "admission",
            "message": "Unrelated pre-session failure",
            "session_id": None,
        },
    ]
    with (
        patch.object(api.session_log, "read", return_value=record),
        patch.object(api.project_diagnostics, "read", return_value=diagnostics),
    ):
        exported = bytes(
            api.research_session_log_download_view(session_id, "/fixture").body
        ).decode()
    for piece in (
        "Status: stopped",
        "Context assembly blocked",
        "mandatory_context_exceeded",
        stop_reason,
        "## Exportable UI diagnostics",
        "context_limit",
    ):
        assert piece in exported, piece
    assert "Unrelated pre-session failure" not in exported


def test_flat_turn_settings_convert_legacy_rounds_without_relabeling() -> None:
    from sigma import research_sessions

    # Global default applies to new Sessions only; legacy snapshots stay intact.
    assert research_sessions._session_configuration(None)["turn_limit"] == 20
    assert research_sessions._session_configuration({})["turn_limit"] == 20
    legacy = research_sessions._session_configuration({"research_rounds": 3, "turns_per_round": 3})
    assert legacy["turn_limit"] == 9
    assert not legacy["unlimited_turns"]
    assert research_sessions._session_configuration({"turn_limit": 17})["turn_limit"] == 17
    assert research_sessions._session_configuration(
        {"single_round_unlimited_turns": True, "research_rounds": 1, "turns_per_round": 4}
    )["unlimited_turns"]
    # Existing saved slot numbers remain the canonical history; a flat turn
    # presentation does not alter the old schedule divisor.
    saved = {"scheduler_version": 2, "turns_per_round": 3}
    assert research_sessions._paired_round_position(saved, 7) == (3, 1)
    assert research_sessions._paired_round_position(saved, 9) == (3, 3)


def test_user_turn_default_migration_and_validation(root: Path) -> None:
    from sigma import global_research_settings, research_sessions
    from sigma.projects import ProjectError

    target = root / "global-turn-settings.json"
    with patch.object(global_research_settings, "_path", return_value=target):
        assert global_research_settings.load_config()["default_turn_limit"] == 20
        legacy = global_research_settings._defaults()
        legacy.pop("default_turn_limit")
        legacy["limits"].update(research_rounds=3, turns_per_round=4, model_calls=24)
        target.write_text(json.dumps({"version": 1, **legacy}), encoding="utf-8")
        target.chmod(0o600)
        assert global_research_settings.load_config()["default_turn_limit"] == 12
        saved = global_research_settings.save_config({"default_turn_limit": 3}, flat_limits=True)
        assert saved["default_turn_limit"] == 3
        persisted = json.loads(target.read_text(encoding="utf-8"))
        assert persisted["version"] == 2
        assert not {"research_rounds", "turns_per_round", "scheduler_version", "model_calls"} & set(
            persisted["limits"]
        )
        assert global_research_settings.load_config()["default_turn_limit"] == 3
        for invalid in (0, 1201, True, "3"):
            try:
                global_research_settings.save_config(
                    {"default_turn_limit": invalid}, flat_limits=True
                )
            except ProjectError:
                pass
            else:
                raise AssertionError("Invalid turn default was accepted")
        assert global_research_settings.load_config()["default_turn_limit"] == 3

    # Flat session admission is independent of the old global protocol.
    stored = {**research_sessions.NEW_DEFAULT_LIMITS, "research_rounds": 5, "model_calls": 30}
    result = research_sessions._session_start_limits(
        stored, research_sessions.NEW_DEFAULT_LIMITS, flat=True
    )
    assert result["scheduler_version"] == 2
    assert result["research_rounds"] == result["turns_per_round"] == 1
    assert result["model_calls"] == 2
    assert result["session_duration_minutes"] == stored["session_duration_minutes"]


def test_complete_transcript_export_groups_turns_newest_first() -> None:
    events = [
        {
            "seq": 1,
            "timestamp": "2026-11-18T01:00:00Z",
            "type": "provider_request",
            "request_id": "a",
            "role": "investigator",
            "round": 1,
            "strategy_id": "alpha",
        },
        {
            "seq": 2,
            "timestamp": "2026-11-18T01:00:01Z",
            "type": "provider_response",
            "request_id": "a",
            "response": {"output_text": "First argument"},
        },
        {
            "seq": 3,
            "timestamp": "2026-11-18T01:00:02Z",
            "type": "provider_request",
            "request_id": "b",
            "role": "skeptic",
            "round": 2,
            "strategy_id": "alpha",
        },
        {
            "seq": 4,
            "timestamp": "2026-11-18T01:00:03Z",
            "type": "provider_response",
            "request_id": "b",
            "response": {"output_text": "Second argument"},
        },
        {
            "seq": 5,
            "timestamp": "2026-11-18T01:00:04Z",
            "type": "retention_limit",
            "message": "Earlier diagnostics were omitted",
        },
    ]
    exported = session_log.transcript_markdown_export(events, [], {"number": 7}, "Research")
    assert exported.index("## Turn 2") < exported.index("## Turn 1")
    assert "Second argument" in exported
    assert "First argument" in exported
    assert "Earlier diagnostics were omitted" in exported


def _completed_pair_step(role: str, cycle: int) -> dict:
    return {
        "id": f"{role}-{cycle}",
        "role": role,
        "cycle": cycle,
        "strategy_id": "strategy-a",
        "status": "completed",
    }


def _extended_session_record() -> dict:
    """Small scheduler_v2 checkpoint after one completed Investigator/Skeptic pair."""
    return {
        "status": "completed",
        "settings_extended": True,
        "scheduler_version": 2,
        "cycle_limit": 2,
        "call_limit": 4,
        "calls_used": 2,
        "strategy_runs": [
            {
                "strategy_id": "strategy-a",
                "status": "ended",
                "cycle": 1,
                "pending_investigation": None,
            }
        ],
        "steps": [
            _completed_pair_step("investigator", 1),
            _completed_pair_step("skeptic", 1),
        ],
    }


def test_extended_completed_session_plans_new_slots_without_replaying_history() -> None:
    from sigma import research_sessions

    saved = _extended_session_record()
    plan, error = research_sessions._protocol_completion_recovery_plan(saved)
    assert error is None, error
    assert plan is not None
    assert plan["completed_turns"] == 2
    assert plan["required_calls"] == 2
    assert plan["branches"] == [
        {
            "strategy_id": "strategy-a",
            "role": "investigator",
            "cycle": 2,
            "recovery_context": plan["branches"][0]["recovery_context"],
        }
    ]
    assert plan["branches"][0]["recovery_context"]["new_request"] is True
    assert saved["steps"] == [
        _completed_pair_step("investigator", 1),
        _completed_pair_step("skeptic", 1),
    ]
    # No extension marker means a completed Session must stay completed.
    saved["settings_extended"] = False
    rejected, reason = research_sessions._protocol_completion_recovery_plan(saved)
    assert rejected is None
    assert reason


def test_extension_preserves_partial_pair_and_refuses_duplicate_accepted_steps() -> None:
    from sigma import research_sessions

    saved = _extended_session_record()
    saved["steps"].append(_completed_pair_step("investigator", 2))
    saved["strategy_runs"][0]["cycle"] = 1
    saved["strategy_runs"][0]["pending_investigation"] = {"claim": "Pending review"}
    plan, error = research_sessions._protocol_completion_recovery_plan(saved)
    assert error is None, error
    assert plan is not None and plan["required_calls"] == 1
    assert plan["branches"][0]["role"] == "skeptic"
    assert plan["branches"][0]["cycle"] == 2
    saved["steps"].append(_completed_pair_step("investigator", 2))
    rejected, reason = research_sessions._protocol_completion_recovery_plan(saved)
    assert rejected is None
    assert isinstance(reason, str) and "duplicate" in reason.lower()


def test_unlimited_turn_growth_does_not_extend_finished_branches() -> None:
    from sigma import research_sessions

    record = {
        "session_settings": {"unlimited_turns": True},
        "scheduler_version": 2,
        "cycle_limit": 2,
        "call_ceiling_cycles": 2,
        "call_limit": 6,
        "supervisor_ceiling_calls": 2,
        "total_token_limit": 1000000,
        "output_token_limit": 256,
        "model": "gpt-6",
        "turns_are_flat": True,
        "strategy_runs": [{"strategy_id": "strategy-a", "status": "queued", "cycle": 1}],
    }
    assert research_sessions._grow_unlimited_session_turns(record)
    assert record["cycle_limit"] == 3
    assert record["call_limit"] == 9
    assert record["supervisor_ceiling_calls"] == 3
    assert record["turns_per_round"] == 3
    assert not research_sessions._grow_unlimited_session_turns(record)
    record["strategy_runs"][0]["status"] = "ended"
    record["strategy_runs"][0]["cycle"] = 3
    assert not research_sessions._grow_unlimited_session_turns(record)
    assert record["call_limit"] == 9


def test_brainstorm_second_participant_has_constructive_guidance() -> None:
    from sigma import research_sessions

    ordinary = research_sessions._role_instructions("skeptic", {"session_settings": {}})
    brainstorm = research_sessions._role_instructions(
        "skeptic", {"session_settings": {"brainstorm_mode": True}}
    )
    assert "co-investigator with independent intellectual" not in ordinary
    assert "co-investigator with independent intellectual" in brainstorm
    assert "required evidence-review schema" in brainstorm


def test_supervisor_response_validation_and_process_guidance() -> None:
    from sigma import research_sessions, session_supervisor
    from sigma.projects import ProjectError

    answer = {
        "dimensions": {
            "objective_alignment": 4.0,
            "originality": 3.0,
            "substantive_advancement": 2.5,
            "evidence_validation": 1.0,
            "research_health": 5.0,
        },
        "assessment": "The agents have clarified their own assumptions.",
        "action": "nudge",
        "recipient": "ai_2",
        "guidance": "State the uncertainty in your own argument.",
        "breakthrough_candidate": False,
        "breakthrough_detail": "",
    }
    assert session_supervisor.parse_assessment(json.dumps(answer)) == answer
    bad_scores = dict(answer)
    bad_scores["dimensions"] = {**answer["dimensions"], "evidence_validation": 11.0}
    try:
        session_supervisor.parse_assessment(json.dumps(bad_scores))
    except ProjectError:
        pass
    else:
        raise AssertionError("An out-of-range dimension score was accepted")
    assert "State the uncertainty" in research_sessions._role_instructions(
        "skeptic",
        {
            "session_settings": {"supervisor_mode": "light"},
            "supervisor_guidance": answer["guidance"],
        },
    )
    assert "State the uncertainty" not in research_sessions._role_instructions(
        "investigator", {"session_settings": {"supervisor_mode": "none"}}
    )
    answer["recipient"] = None
    try:
        session_supervisor.parse_assessment(json.dumps(answer))
    except ProjectError:
        pass
    else:
        raise AssertionError("A non-addressed supervisor nudge was accepted")


def test_supervisor_usage_is_authoritative_and_uncertain_cost_is_retained() -> None:
    from sigma import research_sessions

    record = {
        "status": "running",
        "steps": [
            {
                "status": "completed",
                "token_usage": {"input_tokens": 20, "output_tokens": 7},
            }
        ],
        "supervisor_reviews": [
            {
                "status": "completed",
                "token_usage": {"input_tokens": 13, "output_tokens": 5},
            }
        ],
    }
    research_sessions._refresh_token_accounting(record)
    assert record["tokens_used"] == 45
    assert record["token_usage_status"] == "complete"
    record["supervisor_reviews"].append(
        {
            "status": "interrupted",
            "attempt_status": "unknown",
        }
    )
    research_sessions._refresh_token_accounting(record)
    assert record["tokens_used"] == 45
    assert record["token_usage_status"] == "partial"


def test_abandoned_supervisor_reservation_preserves_full_liability() -> None:
    from sigma import research_budget
    from sigma.research_budget import BudgetExceeded

    ledger = research_budget.new_ledger(
        call_limit=3,
        input_token_limit=30000,
        output_tokens_per_call=100,
        cost_limit_usd=10.0,
        input_price_per_million=1.0,
        output_price_per_million=10.0,
    )
    original = research_budget.reserve_before_dispatch(
        ledger, call_id="supervisor", request_body=b"process review"
    )
    original["purpose"] = "supervisor"
    research_budget.mark_unknown(ledger, call_id="supervisor")
    held_cost = original["cost_bound_usd"]
    research_budget.authorize_supervisor_recovery_after_unknown(ledger, call_id="supervisor")
    assert ledger["blocked_reason"] is None
    assert original["status"] == "unknown_supervisor_abandoned"
    assert original["cost_bound_usd"] == held_cost
    assert original["input_token_bound"] > 0
    second = research_budget.reserve_before_dispatch(
        ledger, call_id="research", request_body=b"next original role"
    )
    research_budget.mark_unknown(ledger, call_id="research")
    assert second["status"] == "unknown"
    try:
        research_budget.authorize_supervisor_recovery_after_unknown(ledger, call_id="research")
    except BudgetExceeded:
        pass
    else:
        raise AssertionError("An unrelated uncertain role call was cleared")


def test_pending_supervisor_reviews_only_run_once_after_resume() -> None:
    from sigma import research_sessions

    calls = []
    record = {
        "status": "running",
        "session_settings": {"supervisor_mode": "light"},
        "steps": [
            {**_completed_pair_step("investigator", 1), "output": {"claim": "A"}},
            {**_completed_pair_step("skeptic", 1), "output": {"response": "B"}},
        ],
        "supervisor_reviews": [],
    }

    async def fake_supervisor(_session_id, _path, strategy_id, cycle, _lock):
        calls.append((strategy_id, cycle))
        record["supervisor_reviews"].append(
            {
                "pair_key": f"{strategy_id}:{cycle}",
                "status": "completed",
            }
        )

    async def run():
        with (
            patch.object(research_sessions, "_read", return_value=record),
            patch.object(research_sessions, "_portfolio_supervisor_call", fake_supervisor),
        ):
            lock = asyncio.Lock()
            await research_sessions._supervise_completed_pairs("session", "fake", lock)
            await research_sessions._supervise_completed_pairs("session", "fake", lock)

    asyncio.run(run())
    assert calls == [("strategy-a", 1)]


def test_transcript_conversion_uses_server_saved_event_only() -> None:
    from sigma import text_conversion
    from sigma.projects import ProjectError

    text = "Claim: x_i is unverified, and the scope remains limited."
    record = {
        "steps": [
            {
                "id": "step",
                "request_id": "request",
                "role": "investigator",
                "status": "completed",
                "output": text,
            }
        ]
    }
    event = {
        "seq": 5,
        "type": "provider_response",
        "role": "investigator",
        "request_id": "request",
        "step_id": "step",
        "response": {"output_text": text},
    }
    snapshot: dict[str, Any] = {
        "project_id": "project",
        "events": [event],
        "session": {"status": "completed"},
        "transcript_state": session_log.transcript_saved_steps(record),
    }

    def resolve(field="event.5"):
        return text_conversion._saved_transcript_text("saved", "session", field, "project")

    def rejected(field="event.5"):
        try:
            resolve(field)
        except ProjectError:
            return
        raise AssertionError("Unverified transcript event was converted")

    with patch.object(session_log, "read", return_value=snapshot):
        assert resolve() == text
        rejected("event.6")
        rejected("../event.5")
        snapshot["events"] = [event, {**event, "seq": 6, "type": "provider_failure"}]
        rejected()
        snapshot["events"] = [event, {**event, "request_id": "other"}]
        rejected()
        snapshot["events"] = [event]
        snapshot["transcript_state"] = []
        rejected()
        snapshot["transcript_state"] = session_log.transcript_saved_steps(record)
        text_conversion._verify_transcript_source(
            "saved", "session", "event.5", "project", hashlib.sha256(text.encode()).hexdigest()
        )
        snapshot["events"].append({**event, "seq": 6, "type": "provider_failure"})
        try:
            text_conversion._verify_transcript_source(
                "saved", "session", "event.5", "project", hashlib.sha256(text.encode()).hexdigest()
            )
        except ProjectError:
            pass
        else:
            raise AssertionError("Late terminal evidence did not invalidate conversion")
        review = {
            "step_id": "review",
            "role": "supervisor",
            "status": "completed",
            "text": text,
        }
        snapshot["transcript_state"] = [review]
        snapshot["events"] = [
            {
                "seq": 5,
                "type": "session_event",
                "event_kind": "supervisor.review",
                "role": "supervisor",
                "message": text,
            }
        ]
        assert resolve() == text
        snapshot["events"].append({**snapshot["events"][0], "seq": 6})
        rejected()

    async def exercise_dispatch():
        view = SimpleNamespace(
            project=SimpleNamespace(id="project", title="Fixture", research_mode="literature")
        )
        binding = {"mode": "api_key", "token": "synthetic-fixture"}
        config = {"available": True, "model": "fixture-model", "reasoning_effort": "low"}
        failure = {**event, "seq": 6, "type": "provider_failure"}
        source_digest = hashlib.sha256(text.encode()).hexdigest()
        snapshot["transcript_state"] = session_log.transcript_saved_steps(record)
        snapshot["events"] = [event]
        dispatches = 0
        invalidate_during_dispatch = False

        async def fake_dispatch(*_args, **_kwargs):
            nonlocal dispatches
            dispatches += 1
            if invalidate_during_dispatch:
                snapshot["events"].append(failure)
            return {
                "status": "completed",
                "model": config["model"],
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps({"body": text, "warnings": []}),
                            }
                        ],
                    }
                ],
            }

        async def convert(expected=source_digest):
            return await text_conversion.convert_text(
                "saved",
                "session-transcript",
                "markdown",
                expected_digest=expected,
                expected_project_id="project",
                session_id="session",
                field_path="event.5",
            )

        async def reject(expected=source_digest):
            try:
                await convert(expected)
            except ProjectError:
                return
            raise AssertionError("Ineligible conversion reached completion")

        async def invalidate_configuration(**_kwargs):
            snapshot["events"].append(failure)
            return config

        auth = AsyncMock(return_value=binding)
        with (
            patch.object(session_log, "read", return_value=snapshot),
            patch.object(text_conversion, "inspect_project", return_value=view),
            patch.object(text_conversion, "auth_context", new=auth),
            patch.object(text_conversion, "configuration", new=AsyncMock(return_value=config)),
            patch.object(text_conversion.cloud_workspaces, "enabled", return_value=False),
            patch.object(text_conversion.model_dispatch, "uses_personal_worker", return_value=True),
            patch.object(
                text_conversion.model_dispatch, "private_response_if_selected", new=fake_dispatch
            ),
            patch.object(text_conversion.cloud_research, "settle_provider_attempt"),
            patch.object(text_conversion.httpx, "AsyncClient", side_effect=AssertionError("HTTP")),
        ):
            snapshot["events"] = [event, failure]
            await reject()
            auth.assert_not_awaited()
            snapshot["events"] = [event]
            await reject("server-snapshot")
            auth.assert_not_awaited()
            with patch.object(text_conversion, "configuration", new=invalidate_configuration):
                await reject()
            assert dispatches == 0
            snapshot["events"] = [event]
            result = await convert()
            assert result["body"] == text and result["source_digest"] == source_digest
            assert dispatches == 1
            invalidate_during_dispatch = True
            await reject()
            assert dispatches == 2
            assert snapshot["transcript_state"] == session_log.transcript_saved_steps(record)

    asyncio.run(exercise_dispatch())


def test_running_session_settings_update_preserves_in_flight_slots() -> None:
    """Live edits keep accepted/in-flight work, and never obtain the idle-worker lock."""
    from contextlib import nullcontext
    from copy import deepcopy

    from sigma import projects, research_sessions

    original = {
        "id": "active-fixture",
        "status": "running",
        "scheduler_version": 2,
        "cycle_limit": 2,
        "call_ceiling_cycles": 2,
        "supervisor_ceiling_calls": 2,
        "call_limit": 6,
        "total_token_limit": 1000000,
        "output_token_limit": 256,
        "model": "gpt-6-luna",
        "turns_are_flat": True,
        "turns_per_round": 2,
        "research_round_limit": 1,
        "session_settings": {
            "name": "",
            "brainstorm_mode": False,
            "supervisor_mode": "none",
            "unlimited_turns": False,
            "turn_limit": 2,
        },
        "strategy_runs": [{"strategy_id": "first", "status": "running", "cycle": 2}],
        "steps": [
            {
                "id": "accepted",
                "strategy_id": "first",
                "role": "skeptic",
                "cycle": 1,
                "status": "completed",
            },
            {
                "id": "in-flight",
                "strategy_id": "first",
                "role": "investigator",
                "cycle": 2,
                "status": "running",
            },
        ],
    }
    stored = {"record": deepcopy(original)}
    saves = []

    def read(_path, _session_id):
        return deepcopy(stored["record"])

    def save(_path, record):
        saves.append(deepcopy(record))
        stored["record"] = deepcopy(record)

    async def apply(settings):
        return await research_sessions.update_session_configuration(
            "/live.sigma", "active-fixture", settings
        )

    updated = {
        "name": "Active research",
        "brainstorm_mode": True,
        "supervisor_mode": "heavy",
        "unlimited_turns": False,
        "turn_limit": 3,
    }
    with (
        patch.object(research_sessions, "_read", side_effect=read),
        patch.object(research_sessions, "_save_unlocked", side_effect=save),
        patch.object(research_sessions, "_project_manager_lock", return_value=nullcontext()),
        patch.object(
            research_sessions,
            "_idle_worker_lock",
            side_effect=AssertionError("Live worker was fenced"),
        ),
        patch.object(
            research_sessions, "_recover", side_effect=AssertionError("Running call was recovered")
        ),
        patch.object(projects, "project_write_lock", return_value=nullcontext()),
        patch.object(research_sessions, "_event"),
        patch.object(research_sessions, "_public", side_effect=lambda record: deepcopy(record)),
    ):
        result = asyncio.run(apply(updated))
        assert result["session_settings"] == updated
        assert result["cycle_limit"] == 3
        assert result["call_limit"] == 9
        assert result["steps"] == original["steps"]
        assert result["strategy_runs"] == original["strategy_runs"]
        assert len(saves) == 1
        # A second live edit of name and steering must not reserve more calls.
        again = asyncio.run(apply({**updated, "name": "Renamed", "supervisor_mode": "light"}))
        assert again["session_settings"]["name"] == "Renamed"
        assert again["session_settings"]["supervisor_mode"] == "light"
        assert again["call_limit"] == 9
        assert again["steps"] == original["steps"]
        # Lowering below an in-flight turn requests a graceful stop rather
        # than rejecting the edit. Already accepted/reserved work is retained.
        lowered = asyncio.run(apply({**updated, "turn_limit": 1}))
        assert lowered["session_settings"]["turn_limit"] == 1
        assert lowered["turn_limit_stop_requested"] is True
        assert lowered["steps"] == original["steps"]
        assert lowered["strategy_runs"] == original["strategy_runs"]
        assert lowered["call_limit"] == 9
        assert lowered["call_ceiling_cycles"] == 3
        assert len(saves) == 3


def test_live_settings_recheck_latest_checkpoint_before_persisting() -> None:
    """A different worker may checkpoint between the first read and the write lock."""
    from contextlib import nullcontext
    from copy import deepcopy

    from sigma import projects, research_sessions

    base = {
        "id": "cross-process-fixture",
        "status": "running",
        "scheduler_version": 2,
        "cycle_limit": 3,
        "call_limit": 9,
        "call_ceiling_cycles": 3,
        "supervisor_ceiling_calls": 3,
        "turns_per_round": 3,
        "turns_are_flat": True,
        "research_round_limit": 1,
        "session_settings": {"turn_limit": 3},
        "strategy_runs": [{"strategy_id": "s", "status": "running", "cycle": 1}],
        "steps": [],
    }
    advanced = deepcopy(base)
    advanced["strategy_runs"][0]["cycle"] = 3
    advanced["steps"].append({"role": "investigator", "cycle": 3, "status": "running"})
    reads = iter([base, advanced])
    with (
        patch.object(research_sessions, "_read", side_effect=lambda *_: deepcopy(next(reads))),
        patch.object(research_sessions, "_project_manager_lock", return_value=nullcontext()),
        patch.object(projects, "project_write_lock", return_value=nullcontext()),
        patch.object(research_sessions, "_save_unlocked") as save,
        patch.object(research_sessions, "_event"),
        patch.object(research_sessions, "_public", side_effect=lambda record: deepcopy(record)),
    ):
        result = asyncio.run(
            research_sessions.update_session_configuration(
                "/live.sigma", "cross-process-fixture", {"turn_limit": 2}
            )
        )
        assert result["turn_limit_stop_requested"] is True
        assert result["strategy_runs"] == advanced["strategy_runs"]
        assert result["steps"] == advanced["steps"]
        assert result["call_limit"] == 9
        assert result["session_settings"]["turn_limit"] == 2
        save.assert_called_once()
        assert save.call_args.args[1]["steps"] == advanced["steps"]


def test_transcript_reconciles_saved_steps_without_inventing_history() -> None:
    session = {
        "number": 1,
        "status": "completed",
        "steps": [
            {
                "id": "attempt-a",
                "role": "investigator",
                "strategy_id": "s1",
                "cycle": 1,
                "status": "completed",
                "finished_at": "2026-01-01T00:00:02Z",
                "output": {"summary": "accepted A"},
            },
            {
                "id": "attempt-b",
                "role": "skeptic",
                "strategy_id": "s1",
                "cycle": 1,
                "status": "completed",
                "output": {"summary": "accepted B"},
            },
            {
                "id": "attempt-f",
                "role": "investigator",
                "strategy_id": "s2",
                "cycle": 1,
                "status": "failed",
            },
        ],
    }
    events = [
        {
            "seq": 1,
            "type": "provider_request",
            "request_id": "a",
            "step_id": "attempt-a",
            "timestamp": "2026-01-01T00:00:01Z",
        },
        {
            "seq": 2,
            "type": "provider_response",
            "request_id": "f",
            "step_id": "attempt-f",
            "response": {"output_text": "invalid raw output"},
        },
        {
            "seq": 3,
            "type": "provider_failure",
            "request_id": "f",
            "step_id": "attempt-f",
            "message": "validation failed",
        },
        {"seq": 4, "type": "retention_limit", "message": "Raw retention limit reached."},
    ]
    before = json.dumps([session, events], sort_keys=True)
    saved = session_log.transcript_saved_steps(session)
    assert len(saved) == 3
    assert "finished_at" not in saved[1]
    report = session_log.transcript_markdown_export(events, [], session, "Test", saved)
    assert "Awaiting response" not in report
    assert report.count("Reconstructed from saved state") == 3
    assert "Saved step status: failed." in report
    assert "Response not retained" in report
    assert "accepted A" in report and "accepted B" in report
    assert "invalid raw output" in report and "validation failed" in report
    assert "Raw retention limit reached." in report
    assert "Provider response with recorded failure" in report
    assert json.dumps([session, events], sort_keys=True) == before


def test_transcript_exact_attempt_binding_and_uncertainty() -> None:
    saved = {
        "step_id": "step",
        "request_id": "accepted",
        "strategy_id": "strategy-a",
        "round": 1,
        "role": "investigator",
        "status": "completed",
        "text": "Accepted saved completion",
    }
    raw = {
        "type": "provider_response",
        "seq": 1,
        "step_id": "step",
        "request_id": "older",
        "strategy_id": "strategy-a",
        "round": 1,
        "role": "investigator",
        "response": {"output_text": "Old raw response"},
    }
    for event, step in (
        (raw, saved),
        ({**raw, "request_id": "accepted"}, saved),
        ({**raw, "request_id": None}, saved),
        (raw, {**saved, "request_id": None}),
        ({**raw, "request_id": "accepted", "strategy_id": "other"}, saved),
    ):
        report = session_log.transcript_markdown_export(
            [event], [], {"status": "completed"}, "Test", [step]
        )
        assert "Raw response (acceptance unverified)" in report
        assert "Reconstructed from saved state" in report
        assert "Old raw response" in report and "Accepted saved completion" in report
        assert "· Accepted response" not in report
    matched = {
        **raw,
        "request_id": "accepted",
        "response": {"output_text": saved["text"]},
    }
    report = session_log.transcript_markdown_export(
        [matched], [], {"status": "completed"}, "Test", [saved]
    )
    assert "· Accepted response" in report
    assert "Reconstructed from saved state" not in report
    duplicate = session_log.transcript_markdown_export(
        [matched], [], {"status": "completed"}, "Test", [saved, saved]
    )
    assert duplicate.count("Reconstructed from saved state") == 2
    assert "Uncertain attribution" in duplicate
    assert "· Accepted response" not in duplicate
    duplicate_request = {**saved, "step_id": "different"}
    report = session_log.transcript_markdown_export(
        [matched], [], {"status": "completed"}, "Test", [saved, duplicate_request]
    )
    assert report.count("Reconstructed from saved state") == 2
    assert "· Accepted response" not in report


def test_transcript_unanswered_attempts_and_supervisor_mismatch() -> None:
    saved = {
        "step_id": "step",
        "request_id": "new",
        "role": "skeptic",
        "strategy_id": "strategy-a",
        "round": 1,
        "status": "running",
    }
    request = {
        "type": "provider_request",
        "seq": 1,
        "step_id": "step",
        "request_id": "old",
        "strategy_id": "strategy-a",
        "round": 1,
        "role": "skeptic",
    }
    events = [request, {**request, "seq": 2, "request_id": "new"}]
    active = session_log.transcript_markdown_export(
        events, [], {"status": "running"}, "Test", [saved]
    )
    assert active.count("Awaiting response.") == 1
    assert active.count("Response not retained") == 1
    for status in ("paused", "ended"):
        interrupted = {**saved, "status": "interrupted", "interruption_reason": "backend_restart"}
        report = session_log.transcript_markdown_export(
            events, [], {"status": status}, "Test", [interrupted]
        )
        assert report.count("Response not retained") == 2
        assert "Awaiting response" not in report
        assert "backend_restart" in report
    review = {
        "step_id": "review",
        "role": "supervisor",
        "strategy_id": "strategy-a",
        "round": 1,
        "status": "completed",
        "text": "Saved assessment",
    }
    event = {
        "type": "session_event",
        "event_kind": "supervisor.review",
        "seq": 1,
        "step_id": "review",
        "role": "supervisor",
        "strategy_id": "strategy-a",
        "round": 1,
        "message": "Wrong assessment",
    }
    report = session_log.transcript_markdown_export(
        [event], [], {"status": "completed"}, "Test", [review]
    )
    assert "Raw review (acceptance unverified)" in report
    assert "Saved assessment" in report and "Wrong assessment" in report
    event["message"] = "Saved assessment"
    report = session_log.transcript_markdown_export(
        [event, {**event, "seq": 2}], [], {"status": "completed"}, "Test", [review]
    )
    assert report.count("Raw review (acceptance unverified)") == 2
    assert "Reconstructed from saved state" in report
    # The historical text fallback applies only in the absence of explicit identity.
    historical = {key: value for key, value in event.items() if key != "step_id"}
    report = session_log.transcript_markdown_export(
        [historical], [], {"status": "completed"}, "Test", [review]
    )
    assert "Reconstructed from saved state" not in report
    for raw in (
        {**historical, "request_id": "wrong"},
        {**event, "request_id": "wrong"},
    ):
        report = session_log.transcript_markdown_export(
            [raw], [], {"status": "completed"}, "Test", [review]
        )
        assert "Raw review (acceptance unverified)" in report
        assert "Reconstructed from saved state" in report

    unbound = {key: value for key, value in saved.items() if key != "request_id"}
    possible = session_log.transcript_markdown_export(
        [events[1]], [], {"status": "running"}, "Test", [unbound]
    )
    assert "possibly active; attempt unconfirmed" in possible
    assert "Response not retained" not in possible
    assert "Reconstructed from saved state" in possible
    ambiguous = session_log.transcript_markdown_export(
        events, [], {"status": "running"}, "Test", [unbound]
    )
    assert ambiguous.count("active step; attempt ambiguous") == 2
    assert "Awaiting response" not in ambiguous
    contradictory = session_log.transcript_markdown_export(
        [events[1]], [], {"status": "running"}, "Test", [unbound, {**saved, "step_id": "other"}]
    )
    assert "possibly active" not in contradictory
    assert "Response not retained" in contradictory


def test_transcript_content_evidence_preserves_types_and_rejects_malformed() -> None:
    def evidence(raw: str) -> dict[str, Any]:
        return session_log._transcript_response_evidence({"output_text": raw})

    first = evidence('{"b":[1.0,9007199254740993],"a":{"10":"x","2":"y"}}')
    reordered = evidence('{"a":{"2":"y","10":"x"},"b":[1.0,9007199254740993]}')
    assert first["content_digest"] == reordered["content_digest"]
    assert first["text"] != reordered["text"]
    assert "9007199254740993" in first["text"]
    assert "1.0000000000000001" in evidence('{"a":1.0000000000000001}')["text"]
    for different in (
        '{"b":[1.0,9007199254740992],"a":{"10":"x","2":"y"}}',
        '{"b":[1,9007199254740993],"a":{"10":"x","2":"y"}}',
        '{"b":["1.0",9007199254740993],"a":{"10":"x","2":"y"}}',
        '{"b":[1.0000000000000001,9007199254740993],"a":{"10":"x","2":"y"}}',
    ):
        assert evidence(different)["content_digest"] != first["content_digest"]
    for invalid in ('{"a":1,"a":2}', '{"a":NaN}', '{"a":', '{"password":"secret"}'):
        row = evidence(invalid)
        assert row["content_digest"] is None
        if "password" in invalid:
            assert "secret" not in row["text"]
    saved = {
        "step_id": "step",
        "request_id": "request",
        "status": "completed",
        "role": "investigator",
        **first,
    }
    raw = {
        "seq": 1,
        "type": "provider_response",
        "request_id": "request",
        "response": {"output_text": '{"a":{"2":"y","10":"x"},"b":[1.0,9007199254740993]}'},
    }
    report = session_log.transcript_markdown_export([raw], [], {}, "Test", [saved])
    assert "Accepted response" in report
    assert "Reconstructed from saved state" not in report
    wrong = {**raw, "response": {"output_text": '{"b":[1.0,9007199254740992]}'}}
    report = session_log.transcript_markdown_export([wrong], [], {}, "Test", [saved])
    assert "Raw response (acceptance unverified)" in report
    assert "Reconstructed from saved state" in report


def test_transcript_accepted_wire_commitment_survives_normalization() -> None:
    from sigma import research_sessions

    original = '{"claim":"original reply","reasoning_steps":[]}'
    response = {"output_text": original}
    digest = session_log.transcript_accepted_response_digest(response, original)
    assert digest is not None
    assert session_log.transcript_accepted_response_digest(response, "{}") is None
    assert (
        session_log.transcript_accepted_response_digest(
            {"output_text": '{"password":"secret"}'}, '{"password":"secret"}'
        )
        is None
    )
    step = {
        "id": "step",
        "role": "investigator",
        "status": "completed",
        "output": {"claim": "original reply", "reasoning_steps": [], "continuation_reviews": []},
    }
    research_sessions._save_transcript_acceptance(
        step,
        {
            "_session_log_request_id": "request",
            "_provider_response_audit": {
                "status": "provider_response_received",
                "transcript_accepted_response_digest": digest,
            },
        },
    )
    record = {"steps": [step], "status": "ended"}
    saved = session_log.transcript_saved_steps(record)
    assert saved[0]["accepted_response_digest"] == digest
    assert saved[0]["content_digest"] != digest
    raw = {
        "seq": 2,
        "type": "provider_response",
        "step_id": "step",
        "request_id": "request",
        "role": "investigator",
        "response": response,
    }
    request = {**raw, "seq": 1, "type": "provider_request"}
    events = [request, raw]
    report = session_log.transcript_markdown_export(events, [], record, "Test", saved)
    assert report.count("Accepted response (saved output differs)") == 1
    assert "Saved result (after local processing)" in report
    assert "Continuation reviews" in report
    assert "Reconstructed from saved state" not in report
    assert "acceptance unverified" not in report
    assert (
        session_log.transcript_conversion_source(
            {"events": events, "session": record, "transcript_state": saved}, 2
        )
        is None
    )

    # Even a raw reply equal to normalized saved text is not the committed reply.
    wrong = {**raw, "response": {"output_text": json.dumps(step["output"])}}
    for invalid_events in (
        [request, wrong],
        [request, {**raw, "request_id": "different"}],
        [request, raw, {**raw, "seq": 3}],
        [request, raw, {**raw, "seq": 3, "type": "provider_failure"}],
        [request],
        [],
    ):
        report = session_log.transcript_markdown_export(invalid_events, [], record, "Test", saved)
        assert "Accepted response" not in report
        assert "Reconstructed from saved state" in report
    for invalid_digest in (None, "malformed"):
        unavailable = session_log.transcript_saved_steps(
            {"steps": [{**step, "transcript_accepted_response_digest": invalid_digest}]}
        )
        assert unavailable[0]["accepted_response_digest"] is None
        report = session_log.transcript_markdown_export([wrong], [], record, "Test", unavailable)
        assert "Accepted response" not in report
        assert "Reconstructed from saved state" in report
    running = session_log.transcript_saved_steps({"steps": [{**step, "status": "running"}]})
    assert "accepted_response_digest" not in running[0]
    report = session_log.transcript_markdown_export(
        events, [], {"status": "running"}, "Test", running
    )
    assert "Accepted response" not in report


def test_transcript_legacy_strings_and_contradictory_terminal_evidence() -> None:
    module = (Path(__file__).resolve().parents[1] / "frontend/src/session-transcript.ts").as_uri()

    def project(events, saved, status="completed"):
        evidence = {
            str(event["seq"]): session_log._transcript_event_evidence(event)
            for event in events
            if event["type"] == "provider_response"
        }
        report = session_log.transcript_markdown_export(
            events, [], {"status": status}, "Test", saved
        )
        result = subprocess.run(
            [
                "node",
                "--experimental-strip-types",
                "--input-type=module",
                "-e",
                (
                    f"import {{ projectTranscript }} from {json.dumps(module)};"
                    "import fs from 'node:fs';"
                    "const s=JSON.parse(fs.readFileSync(0,'utf8'));"
                    "console.log(JSON.stringify(projectTranscript(...s)));"
                ),
            ],
            input=json.dumps([events, [], saved, status, evidence]),
            text=True,
            capture_output=True,
            check=False,
            timeout=15,
        )
        # Only synthetic fixture data is passed to this process. Surface a
        # bounded redacted diagnostic instead of hiding the failing JS stack.
        assert result.returncode == 0, session_log._redact(result.stderr[-2000:])
        return report, json.loads(result.stdout)

    base = {
        "id": "step",
        "request_id": "r",
        "role": "investigator",
        "strategy_id": "a",
        "cycle": 1,
        "status": "completed",
    }
    response = {
        "seq": 2,
        "type": "provider_response",
        "request_id": "r",
        "role": "investigator",
        "step_id": "step",
        "strategy_id": "a",
        "round": 1,
    }
    for original, retained, accepted in (
        ('{"a":1,"a":2}', '{"a":2}', False),
        ('{"a":1.0000000000000001}', '{"a":1.0}', False),
        ('{"password":"fixture-secret"}', '{"password":"fixture-secret"}', False),
        ('{"b":2,"a":1}', '{"a":1,"b":2}', True),
    ):
        saved = session_log.transcript_saved_steps({"steps": [{**base, "output": original}]})
        events = [{**response, "response": {"output_text": retained}}]
        report, rows = project(events, saved)
        assert ("· Accepted response" in report) == accepted
        assert any(row["title"] == "Accepted response" for row in rows) == accepted
        assert any(row.get("reconstructed") for row in rows) != accepted
        assert "fixture-secret" not in report
        assert "fixture-secret" not in json.dumps([row["text"] for row in rows])

    request = {**response, "seq": 1, "type": "provider_request"}
    saved = session_log.transcript_saved_steps({"steps": [{**base, "status": "running"}]})
    for terminal in (
        {**response, "strategy_id": "b", "type": "provider_failure"},
        {**response, "strategy_id": "b"},
        {**response, "seq": 0},
    ):
        events = [request, terminal]
        report, rows = project(events, saved, "running")
        assert "Awaiting response" not in report
        assert "contradictory terminal evidence" in report
        assert not any(row.get("pending") for row in rows)
        assert any(row.get("reconstructed") for row in rows)
        assert any("contradictory terminal evidence" in row["title"] for row in rows)
        assert all(row["timestamp"] == "" for row in rows)


def test_transcript_checkpoint_skips_unchanged_large_projection(root: Path) -> None:
    project_file = root / "large.json"
    project_file.write_bytes(b"synthetic checkpoint")
    project_id = "a12ca401-2210-4c88-8fe6-84a33b1e5eea"
    session_id = "d0231c99-5425-4a20-8ff2-fc52c1800b8c"
    record = {
        "session_number": 1,
        "status": "completed",
        "steps": [
            {
                "id": f"step-{index}",
                "role": "investigator",
                "cycle": index + 1,
                "status": "completed",
                "output": {"summary": "synthetic result " * 300},
            }
            for index in range(1200)
        ],
    }
    from sigma import research_sessions

    view = SimpleNamespace(
        project=SimpleNamespace(id=project_id, title="Synthetic", problem="Test"),
    )
    with (
        patch.object(session_log, "inspect_project", return_value=view),
        patch.object(session_log, "project_path", return_value=project_file),
        patch.object(session_log, "_root", return_value=root / "large-logs"),
        patch.object(research_sessions, "get_session", return_value=record),
        patch.object(
            session_log, "transcript_saved_steps", wraps=session_log.transcript_saved_steps
        ) as projection,
    ):
        first = session_log.read(str(project_file), session_id)
        assert len(first["transcript_state"]) == 1200
        assert projection.call_count == 1
        second = session_log.read(
            str(project_file), session_id, first["cursor"], first["transcript_state_version"]
        )
        assert "transcript_state" not in second
        assert projection.call_count == 1
        project_file.write_bytes(b"resumed and checkpointed")
        record["status"] = "running"
        record["steps"].append({"id": "new", "role": "skeptic", "cycle": 1200, "status": "running"})
        third = session_log.read(
            str(project_file), session_id, second["cursor"], second["transcript_state_version"]
        )
        assert projection.call_count == 2
        assert third["transcript_state_version"] != second["transcript_state_version"]
        assert len(third["transcript_state"]) == 1201
        checkpoint = session_log._transcript_checkpoint(project_file, session_id)
        assert checkpoint is not None
        assert (
            session_log._transcript_state_version(
                project_file, project_id, "other-session", checkpoint
            )
            != third["transcript_state_version"]
        )


def test_supervisor_gate_requires_saved_pairs_across_parallel_resume(root: Path) -> None:
    """Exercise production pair selection and reader against on-disk checkpoints."""
    from sigma import research_sessions

    project = root / "transcript-replay.sigma"
    directory = project / "research-sessions"
    directory.mkdir(parents=True)
    session_id = "d0231c99-5425-4a20-8ff2-fc52c1800b8c"
    target = directory / f"{session_id}.json"
    first = {
        **_completed_pair_step("investigator", 1),
        "output": {"claim": "accepted A"},
    }
    skeptic = {
        **_completed_pair_step("skeptic", 1),
        "output": {"response": "accepted B"},
    }
    other_i = {**first, "id": "other-i", "strategy_id": "other"}
    other_s = {**skeptic, "id": "other-s", "strategy_id": "other"}
    record = {
        "id": session_id,
        "project_path": str(project),
        "status": "running",
        "session_settings": {"supervisor_mode": "light"},
        "steps": [first, {**other_s, "id": "other-failed", "status": "failed"}],
        "supervisor_reviews": [],
    }
    observed: list[tuple[str, int]] = []

    def checkpoint() -> None:
        target.write_text(json.dumps(record), encoding="utf-8")

    async def supervise(_session_id, _path, strategy_id, cycle, _lock):
        # Read the actual checkpoint using the production reader; a review
        # cannot dispatch until both accepted steps of this exact pair exist.
        persisted = research_sessions._read(str(project), session_id)
        pair = research_sessions._supervisor_pair_input(persisted, strategy_id, cycle)
        assert pair is not None
        completed_roles = {
            step["role"]
            for step in persisted["steps"]
            if step["status"] == "completed"
            and step["strategy_id"] == strategy_id
            and step["cycle"] == cycle
        }
        assert completed_roles == {"investigator", "skeptic"}
        observed.append((strategy_id, cycle))
        record["supervisor_reviews"].append(
            {"pair_key": f"{strategy_id}:{cycle}", "status": "completed"}
        )
        checkpoint()

    async def run():
        with (
            patch.object(research_sessions, "project_path", return_value=project),
            patch.object(research_sessions, "_portfolio_supervisor_call", supervise),
        ):
            lock = asyncio.Lock()
            checkpoint()
            await research_sessions._supervise_completed_pairs(session_id, str(project), lock)
            assert not observed
            record["steps"].extend([other_i, other_s])
            checkpoint()
            await research_sessions._supervise_completed_pairs(session_id, str(project), lock)
            assert observed == [("other", 1)]
            record["status"] = "paused"
            record["steps"].append(skeptic)
            checkpoint()
            await research_sessions._supervise_completed_pairs(session_id, str(project), lock)
            assert observed == [("other", 1)]
            record["status"] = "running"
            checkpoint()
            await research_sessions._supervise_completed_pairs(session_id, str(project), lock)
            await research_sessions._supervise_completed_pairs(session_id, str(project), lock)
            assert observed == [("other", 1), ("strategy-a", 1)]

    asyncio.run(run())


def test_transcript_structured_output_retains_nested_fields_and_redacts_keys() -> None:
    saved = session_log.transcript_saved_steps(
        {
            "steps": [
                {
                    "id": "step",
                    "role": "investigator",
                    "status": "completed",
                    "output": {
                        "mixed": ["visible", {"nested": "retained", "password": "never disclose"}],
                    },
                }
            ]
        }
    )
    assert "visible" in saved[0]["text"]
    assert "retained" in saved[0]["text"]
    assert "[REDACTED]" in saved[0]["text"]
    assert "never disclose" not in saved[0]["text"]


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="sigma-session-log-") as directory:
        root = Path(directory)
        test_session_log_frames_preserve_multiline_content_and_recover_tail(root / "roundtrip")
        test_session_log_concurrent_appends_are_serialized_and_append_only(root / "parallel")
        test_session_log_event_json_is_valid_for_multiline_and_markdown(root)
        test_readable_markdown_pairs_provider_traffic_and_keeps_canonical_json(root)
        test_legacy_and_markdown_frames_can_be_read_from_the_same_append_only_file(root)
        test_session_log_short_name_is_stable_and_delete_scoped(root / "lifecycle")
        test_save_copy_repairs_only_legacy_short_name_permissions(root / "save-copy")
        test_session_log_failure_is_best_effort(root / "failure")
        test_slow_storage_does_not_block_research_caller_and_keeps_order(root / "slow")
        test_delayed_session_a_write_does_not_block_session_b_read(root / "isolated-read")
        test_project_deletion_waits_for_read_and_cleans_logs(root / "delete-race")
        test_session_log_filename_short_name_fallback_and_sanitization()
        test_saved_reference_diagnostics_and_markdown_export()
        test_session_log_download_route_content_and_name()
        test_project_session_log_exports_latest_and_all()
        test_session_status_and_correlated_errors_match_export()
        test_flat_turn_settings_convert_legacy_rounds_without_relabeling()
        test_user_turn_default_migration_and_validation(root)
        test_complete_transcript_export_groups_turns_newest_first()
        test_transcript_reconciles_saved_steps_without_inventing_history()
        test_transcript_exact_attempt_binding_and_uncertainty()
        test_transcript_unanswered_attempts_and_supervisor_mismatch()
        test_transcript_content_evidence_preserves_types_and_rejects_malformed()
        test_transcript_accepted_wire_commitment_survives_normalization()
        test_transcript_legacy_strings_and_contradictory_terminal_evidence()
        test_transcript_checkpoint_skips_unchanged_large_projection(root)
        test_supervisor_gate_requires_saved_pairs_across_parallel_resume(root)
        test_transcript_structured_output_retains_nested_fields_and_redacts_keys()
        test_extended_completed_session_plans_new_slots_without_replaying_history()
        test_extension_preserves_partial_pair_and_refuses_duplicate_accepted_steps()
        test_unlimited_turn_growth_does_not_extend_finished_branches()
        test_brainstorm_second_participant_has_constructive_guidance()
        test_supervisor_response_validation_and_process_guidance()
        test_supervisor_usage_is_authoritative_and_uncertain_cost_is_retained()
        test_abandoned_supervisor_reservation_preserves_full_liability()
        test_pending_supervisor_reviews_only_run_once_after_resume()
        test_running_session_settings_update_preserves_in_flight_slots()
        test_live_settings_recheck_latest_checkpoint_before_persisting()
        test_transcript_conversion_uses_server_saved_event_only()
        test_versioned_brainstorm_reader_export_and_recorded_pmt()
        # Keep the standalone persistence suite in mandatory verification.
        # Its isolated interpreter avoids sharing the session-log fixture state.
        subprocess.run(
            [sys.executable, str(Path(__file__).with_name("test_brainstorm_messages_1513.py"))],
            check=True,
        )
        from test_project_diagnostics import (
            test_client_report_and_copy_download_share_canonical_record,
            test_logging_failure_is_reported_without_breaking_admission,
            test_pre_session_rejection_persists_same_sanitized_error,
            test_project_errors_survive_reload_without_creating_sessions,
        )

        test_project_errors_survive_reload_without_creating_sessions(root / "diagnostics-project")
        test_client_report_and_copy_download_share_canonical_record(root / "diagnostics-client")
        test_logging_failure_is_reported_without_breaking_admission(root / "diagnostics-cap")
        test_pre_session_rejection_persists_same_sanitized_error(root / "diagnostics-admission")
    print(
        "Session log append, reference diagnostics, filenames, concurrency, redaction and recovery scenarios passed."
    )


def test_versioned_brainstorm_reader_export_and_recorded_pmt():
    from sigma.provider_pmt import PMT, format_pmt

    pmt = PMT("openai", "gpt-6.1-sol", "high", True)
    expected = "ChatGPT:Sol:High"
    assert format_pmt(pmt) == expected
    message = "**Substantive idea.** Test the boundary case."
    session = {
        "steps": [
            {
                "id": "a",
                "role": "investigator",
                "status": "completed",
                "cycle": 1,
                "request_id": "r",
                "brainstorm_message_version": 1,
                "output": {"message": message},
                "pmt": {
                    "provider": pmt.provider,
                    "model": pmt.model,
                    "thinking": pmt.thinking,
                    "sponsored": True,
                },
            },
            {
                "id": "b",
                "role": "skeptic",
                "status": "completed",
                "cycle": 1,
                "brainstorm_message_version": 1,
                "output": {"message": "Alternative."},
            },
            {
                "id": "old",
                "role": "investigator",
                "status": "completed",
                "cycle": 2,
                "output": {"message": "Historical structure."},
            },
        ]
    }
    rows = session_log.transcript_saved_steps(session)
    assert rows[0]["text"] == message
    assert rows[0]["brainstorm_message_version"] == 1
    assert rows[0].get("pmt_label") == expected
    assert "pmt_label" not in rows[1]
    assert "brainstorm_message_version" not in rows[2]
    assert "#### Message" in rows[2]["text"]
    events = [
        {
            "seq": 1,
            "type": "provider_request",
            "request_id": "r",
            "step_id": "a",
            "role": "investigator",
        },
        {
            "seq": 2,
            "type": "provider_response",
            "request_id": "r",
            "step_id": "a",
            "role": "investigator",
            "response": {"output_text": json.dumps({"message": message})},
        },
    ]
    export = session_log.transcript_markdown_export(events, [], {}, "Project", rows)
    assert "### AI #1" in export
    assert "### AI #2" in export
    assert export.count(message) == 1
    assert "Raw event #2" not in export
    assert expected in export
    conversion_sources: dict[int, str] = {}
    session_log.transcript_markdown_export(
        events, [], {}, "Project", rows, conversion_sources=conversion_sources
    )
    assert not conversion_sources


if __name__ == "__main__":
    main()
