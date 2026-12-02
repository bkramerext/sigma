"""Native provider-free regression of Source Material activation on Resume (#1099).

Only external transport and deterministic scheduling barriers are substituted.
No saved findings, branch dispositions, role receipts or activation state are fabricated.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sys
import threading
import zlib
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from provider_replay import ReplayMismatch, synthetic_transport
from research_sessions_part1 import investigation, provider_response, setup, skeptic, wait_for

from sigma import project_evidence, research_supplied_evidence
from sigma import research_sessions as sessions
from sigma.context_optimization.wire_context import decode_context
from sigma.projects import ProjectError, create_strategy
from sigma.research_source_versions import current_receipt, wire_reference
from sigma.rq_architecture_profiles import profiles

OLD = "https://example.org/old-premise.txt"
NEW = "https://example.org/new-premise.txt"
STALE = "https://example.org/interrupted-premise.txt"
OLD_TEXT = b"Original conditional premise: the boundary is finite."
NEW_TEXT = b"New conditional premise: a different local bound is available."
STALE_TEXT = b"Superseded interrupted candidate, not active evidence."
PDF = Path(__file__).resolve().parent / "fixtures/sigma-valid-sample-paper.pdf"
WAIT = 30


def _saved(path: Path, session_id: str) -> dict[str, Any]:
    return sessions._read(str(path), session_id)


def _steps(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        row["id"]: row
        for row in record["steps"]
        if row["role"] in {"investigator", "skeptic"} and row["status"] == "completed"
    }


def _artifact_map(record: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {row["id"]: row for row in record["artifacts"]}


def _audit_body(step: dict[str, Any]) -> bytes:
    audit = step["provider_input_audit"]
    assert audit["kind"] == "exact_provider_request_body"
    assert audit["status"] == "provider_response_received"
    body = zlib.decompress(base64.b64decode(audit["request_body_compressed"], validate=True))
    assert len(body) == audit["request_body_bytes"]
    assert hashlib.sha256(body).hexdigest() == audit["request_body_sha256"]
    return body


def _slot(step: dict[str, Any]) -> tuple[str, int, str]:
    return step["strategy_id"], step["cycle"], step["role"]


def _context(body: bytes) -> dict[str, Any]:
    value = json.loads(body)["input"]
    if isinstance(value, list):
        value = value[0]["content"]
    return decode_context(value)


def _assert_history(
    before: dict[str, Any],
    after: dict[str, Any],
    seen: dict[tuple[str, int, str], bytes],
) -> None:
    for field in ("id", "project_id", "strategy_ids", "research_method_sources"):
        assert after[field] == before[field], field
    assert after["reference_compilation"] == before["reference_compilation"]
    assert after.get("supervisor_reviews", []) == before.get("supervisor_reviews", [])
    old_steps, new_steps = _steps(before), _steps(after)
    for identifier, old in old_steps.items():
        assert identifier in new_steps
        assert new_steps[identifier] == old
        assert _audit_body(new_steps[identifier]) == seen[_slot(old)]
    old_artifacts, new_artifacts = _artifact_map(before), _artifact_map(after)
    assert all(new_artifacts[key] == value for key, value in old_artifacts.items())
    old_ledger = before["hard_budget_ledger"]["calls"]
    new_ledger = after["hard_budget_ledger"]["calls"]
    assert new_ledger[: len(old_ledger)] == old_ledger
    # The original accepted evidence must yield the identical obligation ledger,
    # including unresolved scientific status, after activation and later pairs.
    previous = sessions.obligation_ledger_view(
        list(old_artifacts.values()), accepted_steps=list(old_steps.values())
    )
    preserved = sessions.obligation_ledger_view(
        [new_artifacts[key] for key in old_artifacts],
        accepted_steps=[new_steps[key] for key in old_steps],
    )
    assert previous == preserved


def _assert_sources(
    context: dict[str, Any],
    active: dict[str, Any],
    expected: set[str],
    added: set[str],
) -> None:
    rows = {row["id"]: row for row in context["uploaded_project_evidence"]}
    assert set(rows) == expected
    assert context["source_material_generation"] == wire_reference(active)
    receipt = current_receipt(active)
    assert receipt is not None
    assert {row["id"] for row in receipt["sources"]} == expected
    for row in rows.values():
        assert row["status"] == "retrieved"
        assert row["excerpt"]
        assert hashlib.sha256(row["excerpt"].encode()).hexdigest() == row["excerpt_sha256"]
        saved = next(item for item in receipt["sources"] if item["id"] == row["id"])
        assert row["excerpt_sha256"] == saved["excerpt_sha256"]
    # Verify the exact integrated activation/delta contract, not a substring.
    assert context["source_material_delta"] == {
        "previous_generation": receipt["parent"],
        "added": sorted(added),
        "removed": [],
        "replaced": [],
        "retried": [],
    }
    assert context["source_material_delta"] == receipt["boundary"]["delta"]
    assert receipt["boundary"]["kind"] == "explicit_resume"
    old = next(row for row in rows.values() if row.get("url") == OLD)
    new = next(row for row in rows.values() if row.get("url") == NEW)
    assert OLD_TEXT.decode() in old["excerpt"]
    assert NEW_TEXT.decode() in new["excerpt"]
    pdf = next(row for row in receipt["sources"] if row["id"].startswith("uploaded-pdf:"))
    assert pdf["sha256"] == hashlib.sha256(PDF.read_bytes()).hexdigest()


def _configure(path: Path, cap: int, *, lanes: int = 1) -> None:
    sessions.save_limits(
        str(path),
        {
            **sessions.NEW_DEFAULT_LIMITS,
            "research_rounds": 1,
            "turns_per_round": cap,
            "model_calls": 2 * lanes * cap,
            "maximum_input_tokens_per_session": 600_000,
            "maximum_estimated_cost_usd": 10.0,
        },
    )


async def _trajectory(path: Path, *, pending: bool, parked: bool = False) -> None:
    view, first, credential, config = await setup(path)
    extra = [
        create_strategy(
            path, f"Independent lane {index}", f"Check the finite case {index} independently."
        ).project.strategies[-1]
        for index in (() if pending else (2, 3))
    ]
    lanes = [first.id, *(item.id for item in extra)]
    _configure(path, 3, lanes=len(lanes))
    old_id = "uploaded-link:" + project_evidence.add_link(str(path), OLD)["id"]
    added: set[str] = set()
    fetched: list[str] = []
    seen: dict[tuple[str, int, str], bytes] = {}
    reached, releasing, release_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()
    armed = True
    session_id = ""
    stopped: dict[str, Any] | None = None
    checked_activation = False
    missing = {"kind": "historical_artifact", "target": "absent-unrelated-historical-artifact"}
    original_boundary = sessions._supervise_completed_pairs
    original_role = sessions._portfolio_role_call_with_recovery

    async def barrier() -> None:
        reached.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            # Keep the real worker lock held until the test releases teardown.
            releasing.set()
            await release_cleanup.wait()
            raise

    async def boundary(identifier: str, project: str, lock: asyncio.Lock) -> None:
        nonlocal armed
        await original_boundary(identifier, project, lock)
        record = sessions._read(project, identifier)
        if armed and not pending and len(record["artifacts"]) == 6:
            assert len(_steps(record)) == 12
            armed = False
            await barrier()

    async def role_boundary(
        identifier: str,
        project: str,
        strategy_id: str,
        role: str,
        cycle: int,
        semaphore: asyncio.Semaphore,
        lock: asyncio.Lock,
    ) -> bool:
        nonlocal armed
        if pending and armed and strategy_id == first.id and role == "skeptic" and cycle == 1:
            record = sessions._read(project, identifier)
            branch = next(b for b in record["strategy_runs"] if b["strategy_id"] == strategy_id)
            assert branch["pending_investigation"] is not None
            armed = False
            await barrier()
        return await original_role(identifier, project, strategy_id, role, cycle, semaphore, lock)

    def fetch(url: str) -> tuple[bytes, str, str]:
        fetched.append(url)
        if url == OLD:
            return OLD_TEXT, "text/plain", url
        if url == NEW:
            return NEW_TEXT, "text/plain", url
        raise ReplayMismatch(f"Unexpected Source Material URL: {url}")

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal checked_activation
        body = bytes(request.content)
        context = _context(body)
        role = json.loads(body)["text"]["format"]["name"].removeprefix("research_")
        lane, cycle = context["strategy"]["id"], context["cycle"]
        key = (lane, cycle, role)
        if (
            key in seen
            or role not in {"investigator", "skeptic"}
            or lane not in lanes
            or cycle not in {1, 2, 3}
            or role == "skeptic"
            and (lane, cycle, "investigator") not in seen
        ):
            raise ReplayMismatch(f"Unexpected or duplicate actual provider slot: {key}")
        if stopped is None:
            assert {row["id"] for row in context["uploaded_project_evidence"]} == {old_id}
        else:
            active = _saved(path, session_id)
            _assert_sources(context, active, {old_id} | added, added)
            if not checked_activation:
                _assert_history(stopped, active, seen)
                checked_activation = True
            if pending and key == (first.id, 1, "skeptic"):
                prior = _context(seen[(first.id, 1, "investigator")])
                assert {row["id"] for row in prior["uploaded_project_evidence"]} == {old_id}
                pending_output = next(
                    b["pending_investigation"]
                    for b in active["strategy_runs"]
                    if b["strategy_id"] == first.id
                )
                assert context["investigator_output"]["claim"] == pending_output["claim"]
                accepted_i = next(
                    step
                    for step in _steps(stopped).values()
                    if _slot(step) == (first.id, 1, "investigator")
                )
                assert context["paired_investigator_source_material"] == {
                    "step_id": accepted_i["id"],
                    "generation": None,
                    "qualification": "legacy_unversioned",
                }
                receipt = current_receipt(active)
                assert receipt is not None
                assert (
                    receipt["boundary"]["last_accepted_step_ids"][f"{first.id}:investigator"]
                    == accepted_i["id"]
                )
            if parked and lane == first.id:
                raise ReplayMismatch("Unrelated new SM reopened a parked strategy")
        seen[key] = body
        output = investigation(cycle) if role == "investigator" else skeptic(cycle)
        output["context_requests"] = []
        output["next_opportunities"] = []
        if role == "investigator" and parked and lane == first.id and cycle == 2:
            output["context_requests"] = [missing]
        if role == "skeptic":
            output["prior_opportunity_outcome"] = None
            dependency = None
            mode = "deepen"
            if parked and lane == first.id and cycle == 2:
                match = next(
                    row
                    for row in context["context_retrieval_results"]
                    if row["target"] == missing["target"]
                )
                assert match["dependency_outcome"] != "delivered"
                dependency = match["request_id"]
                mode = "acquire"
                output["context_requests"] = [missing]
            if cycle < 3:
                question = f"Check {lane} at boundary {cycle + 1}."
                # The native adapter otherwise adds a distinct fallback deepen
                # candidate from next_question, bypassing the parked dependency.
                output["next_question"] = question
                output["next_opportunities"] = [
                    {
                        "mode": mode,
                        "question": question,
                        "reason": "Distinct finite test of the unresolved claim.",
                        "expected_progress": "An additional conditional local consequence.",
                        "dependency_request_id": dependency,
                    }
                ]
        return httpx.Response(200, json=provider_response(output))

    profile = profiles()["combined_deterministic"]
    with (
        patch.dict(
            os.environ,
            {**profile.environment(), "SIGMA_REFERENCE_COMPILATION_ENABLED": "false"},
        ),
        synthetic_transport(credential, config, handler),
        patch.object(research_supplied_evidence, "_fetch_url", side_effect=fetch),
        patch.object(sessions, "_supervise_completed_pairs", new=boundary),
        patch.object(sessions, "_portfolio_role_call_with_recovery", new=role_boundary),
    ):
        started = await sessions.start_session(
            str(path),
            first.id,
            str(uuid4()),
            view.project.id,
            credential["identity"],
            strategy_ids=lanes,
        )
        session_id = started["id"]
        try:
            await asyncio.wait_for(reached.wait(), WAIT)
            await sessions.control_session(str(path), session_id, "stop", acknowledge_only=True)
            await asyncio.wait_for(releasing.wait(), WAIT)
            web_id = "uploaded-link:" + project_evidence.add_link(str(path), NEW)["id"]
            pdf_id = (
                "uploaded-pdf:"
                + project_evidence.add_evidence(str(path), "resume-premise.pdf", PDF.read_bytes())[
                    "id"
                ]
            )
            added.update((web_id, pdf_id))
            fenced = _saved(path, session_id)
            try:
                await sessions.control_session(str(path), session_id, "resume")
            except ProjectError as exc:
                assert "still releasing resources" in str(exc)
            else:
                raise AssertionError("Resume crossed the live worker fence")
            assert _saved(path, session_id) == fenced
        finally:
            release_cleanup.set()
        await wait_for(path, session_id, timeout_seconds=WAIT)
        stopped = _saved(path, session_id)
        assert stopped["status"] == "stopped"
        assert set(seen) == {_slot(step) for step in _steps(stopped).values()}
        if pending:
            assert len(seen) == 1 and not stopped["artifacts"]
            assert set(seen) == {(first.id, 1, "investigator")}
        else:
            assert len(seen) == 12 and len(stopped["artifacts"]) == 6
        if parked:
            branch = next(b for b in stopped["strategy_runs"] if b["strategy_id"] == first.id)
            assert branch["adaptive_schedule"]["state"] == "parked"
        assert fetched == [OLD]
        await sessions.control_session(str(path), session_id, "resume")
        await wait_for(path, session_id, timeout_seconds=WAIT)
        final = _saved(path, session_id)
        assert checked_activation
        assert final["status"] in {"ended", "completed", "paused"}
        _assert_history(stopped, final, seen)
        assert fetched == [OLD, NEW]
        expected_slots = {
            (lane, cycle, role)
            for lane in lanes
            for cycle in range(1, 4)
            for role in ("investigator", "skeptic")
            if not (parked and lane == first.id and cycle == 3)
        }
        assert set(seen) == expected_slots
        assert len(_steps(final)) == len(expected_slots)
        assert len(final["artifacts"]) == len(expected_slots) // 2
        assert final["calls_used"] == len(expected_slots)
        prior_ids = set(_steps(stopped))
        for step in _steps(final).values():
            assert _audit_body(step) == seen[_slot(step)]
            if step["id"] not in prior_ids:
                assert step["provider_input_audit"]["source_material_generation"] == wire_reference(
                    final
                )
        assert sum(row["input_tokens"] for row in final["hard_budget_ledger"]["calls"]) == (
            120 * len(expected_slots)
        )
        assert sum(row["output_tokens"] for row in final["hard_budget_ledger"]["calls"]) == (
            80 * len(expected_slots)
        )
        generations = final["source_material_versions"]["generations"]
        assert len(generations) == 2
        assert {row["id"] for row in generations[0]["sources"]} == {old_id}
        assert {row["id"] for row in generations[1]["sources"]} == {old_id} | added
        assert current_receipt(final) == generations[1]
        boundary_receipt = generations[1]["boundary"]
        assert boundary_receipt["calls_used"] == stopped["calls_used"]
        assert boundary_receipt["last_accepted_step_ids"] == {
            f"{step['strategy_id']}:{step['role']}": step["id"]
            for step in stopped["steps"]
            if step["id"] in prior_ids
        }
        if parked:
            branch = next(b for b in final["strategy_runs"] if b["strategy_id"] == first.id)
            assert branch["adaptive_schedule"]["state"] == "parked"


async def _interrupted_candidate(path: Path) -> None:
    """Stop while real native compilation is awaiting a transport thread.

    Its old request can finish after a newer selection is activated; it must
    never replace that selection or dispatch against the stale candidate.
    """
    view, first, credential, config = await setup(path)
    _configure(path, 2)
    reached = asyncio.Event()
    held, release, finished = threading.Event(), threading.Event(), threading.Event()
    seen: dict[tuple[str, int, str], bytes] = {}
    fetched: list[str] = []
    armed = True
    original_boundary = sessions._supervise_completed_pairs
    original_compile = research_supplied_evidence.compile_entry

    async def boundary(identifier: str, project: str, lock: asyncio.Lock) -> None:
        nonlocal armed
        await original_boundary(identifier, project, lock)
        if armed and len(sessions._read(project, identifier)["artifacts"]) == 1:
            armed = False
            reached.set()
            await asyncio.Future()

    def fetch(url: str) -> tuple[bytes, str, str]:
        fetched.append(url)
        if url == STALE:
            held.set()
            # The new generation must finish before the old thread completes.
            if not release.wait(4 * WAIT):
                raise ReplayMismatch("Timed out waiting to release interrupted transport")
            return STALE_TEXT, "text/plain", url
        if url == NEW:
            return NEW_TEXT, "text/plain", url
        raise ReplayMismatch("Unexpected fixture transport URL")

    def compile_entry(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return original_compile(*args, **kwargs)
        finally:
            if args[1].get("url") == STALE:
                finished.set()

    async def handler(request: httpx.Request) -> httpx.Response:
        body = bytes(request.content)
        context = _context(body)
        role = json.loads(body)["text"]["format"]["name"].removeprefix("research_")
        key = (context["strategy"]["id"], context["cycle"], role)
        if key in seen or role not in {"investigator", "skeptic"}:
            raise ReplayMismatch(f"Unexpected interrupted-candidate role: {key}")
        seen[key] = body
        if context["cycle"] == 2:
            evidence = context["uploaded_project_evidence"]
            assert len(evidence) == 1 and evidence[0]["url"] == NEW
            assert STALE_TEXT.decode() not in json.dumps(evidence)
        output = (
            investigation(context["cycle"]) if role == "investigator" else skeptic(context["cycle"])
        )
        return httpx.Response(200, json=provider_response(output))

    with (
        patch.dict(
            os.environ,
            {
                **profiles()["paired_control"].environment(),
                "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
            },
        ),
        synthetic_transport(credential, config, handler),
        patch.object(sessions, "_supervise_completed_pairs", new=boundary),
        patch.object(research_supplied_evidence, "_fetch_url", side_effect=fetch),
        patch.object(research_supplied_evidence, "compile_entry", side_effect=compile_entry),
    ):
        started = await sessions.start_session(
            str(path), first.id, str(uuid4()), view.project.id, credential["identity"]
        )
        session_id = started["id"]
        await asyncio.wait_for(reached.wait(), WAIT)
        await sessions.control_session(str(path), session_id, "stop")
        before = _saved(path, session_id)
        assert len(seen) == 2
        stale = project_evidence.add_link(str(path), STALE)
        try:
            await sessions.control_session(str(path), session_id, "resume")
            assert await asyncio.to_thread(held.wait, WAIT)
            assert len(seen) == 2, "Role dispatched before candidate settled"
            await sessions.control_session(str(path), session_id, "stop")
            await wait_for(path, session_id, timeout_seconds=WAIT)
            assert len(seen) == 2
            project_evidence.set_enabled(str(path), stale["id"], False)
            project_evidence.add_link(str(path), NEW)
            await sessions.control_session(str(path), session_id, "resume")
            await wait_for(path, session_id, timeout_seconds=WAIT)
            after = _saved(path, session_id)
            assert len(seen) == 4
            assert after["status"] in {"ended", "completed"}
            receipt = current_receipt(after)
            assert receipt is not None
            assert [row["url"] for row in receipt["sources"]] == [NEW]
        finally:
            release.set()
            if held.is_set():
                assert await asyncio.to_thread(finished.wait, WAIT)
        await asyncio.sleep(0)
        final = _saved(path, session_id)
        assert current_receipt(final) == receipt
        assert final["uploaded_project_evidence"] == after["uploaded_project_evidence"]
        assert Counter(fetched) == Counter({STALE: 1, NEW: 1})
        _assert_history(before, final, seen)
        assert len(_steps(final)) == 4
        assert len(final["artifacts"]) == 2


async def _legacy_import_equivalence(path: Path) -> None:
    """Real Resume: unchanged imported bytes, addition, then content replacement."""
    view, first, credential, config = await setup(path)
    _configure(path, 4)
    url = "https://example.org/legacy-import.txt"
    extra_url = "https://example.org/independent-addition.txt"
    original = b"Original verified premise: the finite interval is nonempty."
    replacement = b"Corrected verified premise: the finite interval has two elements."
    extra = b"Independent local premise: the construction has a finite boundary."
    original_sha = hashlib.sha256(original).hexdigest()
    replacement_sha = hashlib.sha256(replacement).hexdigest()
    original_boundary = sessions._supervise_completed_pairs
    real_read_link = research_supplied_evidence.read_link
    seen: dict[tuple[str, int, str], bytes] = {}
    reached = asyncio.Event()
    halted: set[int] = set()
    source_id = ""
    extra_id = ""
    session_id = ""
    phase = 1
    fetched: list[str] = []
    extracted: list[str] = []

    async def boundary(identifier: str, project: str, lock: asyncio.Lock) -> None:
        await original_boundary(identifier, project, lock)
        record = sessions._read(project, identifier)
        pairs = len(record["artifacts"])
        if pairs in {1, 2, 3} and pairs not in halted:
            halted.add(pairs)
            reached.set()
            await asyncio.Future()

    def fetch(target: str) -> tuple[bytes, str, str]:
        fetched.append(target)
        if phase in {1, 2} and target == url:
            return original, "text/plain", target
        if phase == 3 and target == extra_url:
            return extra, "text/plain", target
        if phase == 4 and target == url:
            return replacement, "text/plain", target
        raise ReplayMismatch(f"Unexpected legacy import fetch: {target}")

    def read_link(*args: Any, **kwargs: Any) -> dict[str, Any]:
        target = str(args[0])
        extracted.append(target)
        return real_read_link(*args, **kwargs)

    async def handler(request: httpx.Request) -> httpx.Response:
        body = bytes(request.content)
        context = _context(body)
        role = json.loads(body)["text"]["format"]["name"].removeprefix("research_")
        lane, cycle = context["strategy"]["id"], context["cycle"]
        key = (lane, cycle, role)
        if (
            lane != first.id
            or cycle != phase
            or role not in {"investigator", "skeptic"}
            or key in seen
            or role == "skeptic"
            and (lane, cycle, "investigator") not in seen
        ):
            raise ReplayMismatch(f"Unexpected legacy trajectory slot: {key}")
        rows = {row["id"]: row for row in context["uploaded_project_evidence"]}
        expected = {source_id} if cycle <= 2 else {source_id, extra_id}
        assert set(rows) == expected
        source = rows[source_id]
        assert source["content_sha256"] == (replacement_sha if cycle == 4 else original_sha)
        assert (replacement if cycle == 4 else original).decode() in source["excerpt"]
        if cycle <= 2:
            assert "source_material_generation" not in context
            assert "source_material_delta" not in context
            assert source.get("source_version_key") is None
        else:
            active = _saved(path, session_id)
            assert context["source_material_generation"] == wire_reference(active)
            assert context["source_material_delta"] == {
                "previous_generation": cycle - 3,
                "added": [extra_id] if cycle == 3 else [],
                "removed": [],
                "replaced": [source_id] if cycle == 4 else [],
                "retried": [],
            }
            assert rows[extra_id]["content_sha256"] == hashlib.sha256(extra).hexdigest()
            assert extra.decode() in rows[extra_id]["excerpt"]
            if cycle == 3:
                assert source.get("source_version_key") is None
            else:
                assert source["source_version_key"]
        seen[key] = body
        output = investigation(cycle) if role == "investigator" else skeptic(cycle)
        return httpx.Response(200, json=provider_response(output))

    async def stop_at_boundary(pairs: int) -> dict[str, Any]:
        await asyncio.wait_for(reached.wait(), WAIT)
        await sessions.control_session(str(path), session_id, "stop")
        await wait_for(path, session_id, timeout_seconds=WAIT)
        record = _saved(path, session_id)
        assert record["status"] == "stopped"
        assert len(record["artifacts"]) == pairs
        assert len(_steps(record)) == len(seen) == record["calls_used"] == 2 * pairs
        reached.clear()
        return record

    with (
        patch.dict(
            os.environ,
            {
                **profiles()["paired_control"].environment(),
                "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
            },
        ),
        synthetic_transport(credential, config, handler),
        patch.object(sessions, "_supervise_completed_pairs", new=boundary),
        patch.object(research_supplied_evidence, "_fetch_url", side_effect=fetch),
        patch.object(research_supplied_evidence, "read_link", side_effect=read_link),
    ):
        imported = research_supplied_evidence.import_link(str(path), url)
        assert imported["status"] == "imported"
        identifier = imported["entry"]["id"]
        source_id = "uploaded-link:" + identifier
        started = await sessions.start_session(
            str(path), first.id, str(uuid4()), view.project.id, credential["identity"]
        )
        session_id = started["id"]
        initial = await stop_at_boundary(1)
        legacy = initial["uploaded_project_evidence"][0]
        assert legacy["id"] == source_id
        assert legacy["content_sha256"] == original_sha
        assert legacy.get("source_version_key") is None and legacy.get("import_sha256") is None
        assert "source_material_versions" not in initial
        assert fetched == [url]
        snapshot = legacy["snapshot_path"]
        historical = {
            suffix: project_evidence._read(str(path), snapshot + suffix)
            for suffix in (".bin", ".json")
        }
        assert historical[".bin"] == original and historical[".json"] is not None

        phase = 2
        same = research_supplied_evidence.import_link(
            str(path), url, identifier=identifier, expected_url=url
        )
        assert same["status"] == "imported" and same["entry"]["id"] == identifier
        # Reimport itself necessarily retrieves and validates the input. The
        # subsequent explicit Resume must not perform either operation again.
        with (
            patch.object(
                research_supplied_evidence,
                "_fetch_url",
                side_effect=AssertionError("Unexpected same-content Resume retrieval"),
            ) as no_fetch,
            patch.object(
                research_supplied_evidence,
                "read_link",
                side_effect=AssertionError("Unexpected same-content Resume extraction"),
            ) as no_extract,
        ):
            await sessions.control_session(str(path), session_id, "resume")
            unchanged = await stop_at_boundary(2)
            no_fetch.assert_not_called()
            no_extract.assert_not_called()
        _assert_history(initial, unchanged, seen)
        assert "source_material_versions" not in unchanged
        assert "pending_source_material" not in unchanged
        assert unchanged["uploaded_project_evidence"] == [legacy]
        assert (
            unchanged["supplied_evidence_compilation"] == initial["supplied_evidence_compilation"]
        )
        assert fetched == [url, url]

        phase = 3
        extra_id = "uploaded-link:" + project_evidence.add_link(str(path), extra_url)["id"]
        before_fetch, before_extract = len(fetched), len(extracted)
        await sessions.control_session(str(path), session_id, "resume")
        added = await stop_at_boundary(3)
        _assert_history(unchanged, added, seen)
        assert fetched[before_fetch:] == extracted[before_extract:] == [extra_url]
        generations = added["source_material_versions"]["generations"]
        assert len(generations) == 2
        assert generations[0]["sources"] == [legacy]
        first_activation = generations[1]
        assert current_receipt(added) == first_activation
        assert first_activation["boundary"]["delta"]["added"] == [extra_id]
        assert first_activation["boundary"]["delta"]["replaced"] == []
        equivalences = first_activation["boundary"]["legacy_import_equivalences"]
        assert len(equivalences) == 1
        assert equivalences[0]["source_id"] == source_id
        assert equivalences[0]["verified_import_sha256"] == original_sha
        assert equivalences[0]["qualification"] == "verified_legacy_frozen_bytes"
        assert next(row for row in first_activation["sources"] if row["id"] == source_id) == legacy

        phase = 4
        changed = research_supplied_evidence.import_link(
            str(path), url, identifier=identifier, expected_url=url
        )
        assert changed["status"] == "imported" and changed["entry"]["id"] == identifier
        before_extract = len(extracted)
        with patch.object(
            research_supplied_evidence,
            "_fetch_url",
            side_effect=AssertionError("Changed imported bytes must not require another fetch"),
        ) as no_fetch:
            await sessions.control_session(str(path), session_id, "resume")
            await wait_for(path, session_id, timeout_seconds=WAIT)
            no_fetch.assert_not_called()
        final = _saved(path, session_id)
        assert final["status"] in {"ended", "completed"}
        assert final["calls_used"] == len(seen) == len(_steps(final)) == 8
        assert len(final["artifacts"]) == 4
        assert extracted[before_extract:] == [url]
        _assert_history(added, final, seen)
        _assert_history(initial, final, seen)
        last = current_receipt(final)
        assert last is not None and last["generation"] == 2
        assert final["source_material_versions"]["generations"][:2] == generations
        assert last["boundary"]["delta"]["replaced"] == [source_id]
        assert not last["boundary"].get("legacy_import_equivalences")
        current = next(row for row in last["sources"] if row["id"] == source_id)
        assert current["import_sha256"] == current["content_sha256"] == replacement_sha
        assert current["snapshot_path"] != snapshot
        assert current["source_version_key"]
        for suffix, data in historical.items():
            assert project_evidence._read(str(path), snapshot + suffix) == data
        for step in _steps(final).values():
            assert _audit_body(step) == seen[_slot(step)]


def _fixture_domain_status(url: str) -> str:
    if url not in {
        OLD,
        NEW,
        STALE,
        "https://example.org/legacy-import.txt",
        "https://example.org/independent-addition.txt",
    }:
        raise ReplayMismatch("Unexpected source validation URL in offline fixture")
    return "valid"


async def run() -> None:
    # The real editor validates DNS before writing a Source Material entry.
    # Substitute only that external resolver for these exact synthetic URLs.
    # synthetic_transport retains its strict socket/DNS prohibition.
    with (
        patch("sigma.reference_titles.domain_status", side_effect=_fixture_domain_status),
        TemporaryDirectory(prefix="sigma-sm-resume-") as directory,
    ):
        root = Path(directory)
        await _trajectory(root / "two-pairs.sigma", pending=False)
        print("PASS three-strategy 12 to 18 accepted role calls, exact SM history")
        await _trajectory(root / "pending-skeptic.sigma", pending=True)
        print("PASS pending Skeptic same slot and Stop/Resume teardown fence")
        await _trajectory(root / "parked.sigma", pending=False, parked=True)
        print("PASS unrelated Source Material does not reopen parked branch")
        await _interrupted_candidate(root / "stale-candidate.sigma")
        print("PASS interrupted candidate cannot replace newer active evidence")
        await _legacy_import_equivalence(root / "legacy-import-equivalence.sigma")
        print("PASS verified legacy reimport no-op, addition-only and changed-digest Resume")


if __name__ == "__main__":
    asyncio.run(run())
