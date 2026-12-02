"""Regression tests for SIGMA's versioned, research-aware paper scoring."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import multiprocessing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import AsyncMock, patch

from sigma import paper_acceptance, paper_scores, papers
from sigma.projects import ProjectError, initialize_project


def judgment() -> paper_scores.PaperJudgment:
    return paper_scores.PaperJudgment.model_validate(
        {
            "tex_correctness": {"earned": 80, "explanation": "Typesetting is mostly sound."},
            "readability": {"earned": 76, "explanation": "Some sections require rereading."},
            "sustained_answer": {"earned": 72, "explanation": "The conclusion is qualified."},
            "research_rigor": {
                "earned": 68,
                "explanation": "Some alternate explanations are unchecked.",
            },
            "evidence": {
                "earned": 82,
                "explanation": "Several material citations need verification.",
            },
            "visuals": {"earned": 90, "explanation": "One chart could be more clearly labelled."},
        }
    )


def project_judgment(
    *, status: str = "unverified", check: str = "met", completeness: str = "partial"
) -> paper_scores.ProjectPaperJudgment:
    value = judgment().model_dump()
    assessment: dict[str, Any] = {
        field: {"status": "met", "explanation": "The rendered material was assessed."}
        for field in paper_acceptance.CHECK_FIELDS
    }
    assessment["material_uncertainty"]["status"] = check
    assessment["research_completeness"] = completeness
    assessment["questions"] = (
        []
        if status == "unverified"
        else [
            {
                "source_field": "problem",
                "start_offset": 0,
                "excerpt": "Compare two methods.",
                "status": status,
                "pages": [1],
                "explanation": "The sampled first page records the reader-facing treatment.",
            }
        ]
    )
    value["reader_assessment"] = assessment
    return paper_scores.ProjectPaperJudgment.model_validate(value)


def test_scoring_weights_and_normalized_total() -> None:
    sha = "a" * 64
    score = paper_scores._make_score(judgment(), sha)
    assert paper_scores.RUBRIC_VERSION == 4
    assert score["rubric_version"] == paper_scores.LEGACY_RUBRIC_VERSION == 3
    assert sum(paper_scores.WEIGHTS.values()) == 100
    assert all(weight >= 10 for weight in paper_scores.WEIGHTS.values())
    assert [score["categories"][key]["weight"] for key in paper_scores.WEIGHTS] == [
        0.10,
        0.20,
        0.15,
        0.30,
        0.15,
        0.10,
    ]
    assert [
        f"{score['categories'][key]['earned']}/{score['categories'][key]['max']}"
        for key in paper_scores.WEIGHTS
    ] == [
        "80/100",
        "76/100",
        "72/100",
        "68/100",
        "82/100",
        "90/100",
    ]
    # 8 + 15.2 + 10.8 + 20.4 + 12.3 + 9 = 75.7, rounded half up.
    assert score["total"] == 76
    assert f"{score['total']}/100" == "76/100"
    assert paper_scores.validate_score(score, sha) == score
    assert paper_scores.validate_score(score, "b" * 64) is None
    assert paper_scores.cached_score({"pdf_sha256": sha, "score": score}) == score

    for key in paper_scores.WEIGHTS:
        invalid = copy.deepcopy(score)
        invalid["categories"][key]["earned"] = 101
        assert paper_scores.validate_score(invalid, sha) is None
        invalid = copy.deepcopy(score)
        invalid["categories"][key]["earned"] = 0
        assert paper_scores.validate_score(invalid, sha) is None
        invalid = copy.deepcopy(score)
        invalid["categories"][key]["earned"] = 1.5
        assert paper_scores.validate_score(invalid, sha) is None
        invalid = copy.deepcopy(score)
        invalid["categories"][key]["weight"] = 0.99
        assert paper_scores.validate_score(invalid, sha) is None
        invalid = copy.deepcopy(score)
        invalid["categories"][key]["max"] = 99
        assert paper_scores.validate_score(invalid, sha) is None

    invalid = copy.deepcopy(score)
    invalid["total"] = 77
    assert paper_scores.validate_score(invalid, sha) is None
    invalid = copy.deepcopy(score)
    invalid["rubric_version"] += 1
    assert paper_scores.validate_score(invalid, sha) is None  # v4 requires reader assessment
    invalid = copy.deepcopy(score)
    del invalid["categories"]["research_rigor"]
    assert paper_scores.validate_score(invalid, sha) is None
    invalid = copy.deepcopy(score)
    invalid["categories"]["extra"] = {
        "earned": 1,
        "max": 100,
        "weight": 0.10,
        "explanation": "Extra",
    }
    assert paper_scores.validate_score(invalid, sha) is None

    assert paper_scores.normalize_total(0, 100) == 0
    assert paper_scores.normalize_total(1, 200) == 1
    assert paper_scores.normalize_total(100, 100) == 100
    try:
        paper_scores.normalize_total(101, 100)
    except ValueError:
        pass
    else:
        raise AssertionError("Out-of-bounds normalized score accepted")


def test_score_bounds_and_best_known_only() -> None:
    sha = "f" * 64
    low = paper_scores._make_score(judgment(), sha)
    high = copy.deepcopy(low)
    high["categories"]["research_rigor"]["earned"] = 78
    high["total"] += 3
    assert paper_scores.best_score([]) is None
    assert (
        paper_scores.best_score([{"score": None, "pdf_available": True, "pdf_sha256": sha}]) is None
    )
    assert (
        paper_scores.best_score(
            [
                {"score": low, "pdf_available": True, "pdf_sha256": sha},
                {"score": high, "pdf_available": True, "pdf_sha256": sha},
                {"score": None, "pdf_available": True, "pdf_sha256": sha},
            ]
        )
        == 79
    )
    assert (
        paper_scores.best_score(
            [
                {"score": high, "pdf_available": False, "pdf_sha256": sha},
                {"score": low, "pdf_available": True, "pdf_sha256": sha},
            ]
        )
        == 76
    )
    assert (
        paper_scores.best_score(
            [
                {"score": high, "pdf_available": True, "pdf_sha256": "0" * 64},
            ]
        )
        is None
    )


def test_score_persists_per_version_and_deleted_highest_falls_back() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "scores.sigma"
        view = initialize_project(path, "Paper Scoring", "Compare two papers.")
        ids = ("a" * 32, "b" * 32)
        for version, paper_id in enumerate(ids):
            papers._save(
                str(path),
                {
                    "schema_version": 1,
                    "paper_id": paper_id,
                    "project_id": view.project.id,
                    "created_at": f"2026-11-0{version + 1}T00:00:00+00:00",
                    "snapshot_sha256": "c" * 64,
                    "draft": {"title": "A saved paper"},
                    "generation": {},
                    "validation_warnings": [],
                },
                b"%PDF-fixture" + bytes([version]),
            )
        assert len(papers.list_papers(str(path))) == 2
        records = [papers.get_paper(str(path), paper_id) for paper_id in ids]
        for index, record in enumerate(records):
            score = paper_scores._make_score(judgment(), record["pdf_sha256"])
            if index:
                score["categories"]["research_rigor"]["earned"] += 10
                score["total"] += 3
            paper_scores._save_score(str(path), ids[index], score)
        list_after_reload = papers.list_papers(str(path))
        assert all(item["score"] is not None for item in list_after_reload)
        assert paper_scores.best_score(list_after_reload) == 79
        assert len(list_after_reload) == 2
        papers.delete_paper(str(path), ids[1])
        remaining = papers.list_papers(str(path))
        assert len(remaining) == 1
        assert paper_scores.best_score(remaining) == 76


def test_scoring_is_single_flight_and_cache_hit_avoids_provider() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "score-once.sigma"
            view = initialize_project(path, "Scoring Test", "Evaluate a saved paper.")
            paper_id = "d" * 32
            papers._save(
                str(path),
                {
                    "schema_version": 1,
                    "paper_id": paper_id,
                    "project_id": view.project.id,
                    "created_at": "2026-11-01T00:00:00+00:00",
                    "snapshot_sha256": "c" * 64,
                    "draft": {"title": "Scored paper"},
                    "generation": {},
                    "validation_warnings": [],
                },
                b"%PDF-fixture",
            )
            auth = {"identity": "test-binding", "mode": "api_key", "token": "test-token"}
            calls = 0

            async def provider(*args: object, **kwargs: object):
                nonlocal calls
                calls += 1
                await asyncio.sleep(0.03)
                return project_judgment(), "mock"

            with (
                patch("sigma.openai_connection.auth_context", new=AsyncMock(return_value=auth)),
                patch(
                    "sigma.proposals.configuration",
                    new=AsyncMock(
                        return_value={
                            "available": True,
                            "model": "test",
                            "reasoning_effort": "medium",
                        }
                    ),
                ),
                patch.object(paper_scores, "_context", return_value={"pdf": "fixture"}),
                patch.object(papers, "_provider_structured", new=provider),
            ):
                first, second = await asyncio.gather(
                    paper_scores.score_paper(str(path), paper_id, "test-binding", view.project.id),
                    paper_scores.score_paper(str(path), paper_id, "test-binding", view.project.id),
                )
                assert first == second and calls == 1
                third = await paper_scores.score_paper(
                    str(path), paper_id, "test-binding", view.project.id
                )
                assert third == first and calls == 1
                assert papers.list_papers(str(path))[0]["score"] == first
                rescored = await paper_scores.score_paper(
                    str(path), paper_id, "test-binding", view.project.id, force=True
                )
                assert rescored == first and calls == 2

    asyncio.run(scenario())


def test_stale_scoring_request_rechecks_cache_after_authentication_wait() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "score-stale-reader.sigma"
            view = initialize_project(path, "Scoring race", "Avoid a duplicate score call.")
            paper_id = "e" * 32
            papers._save(
                str(path),
                {
                    "schema_version": 1,
                    "paper_id": paper_id,
                    "project_id": view.project.id,
                    "created_at": "2026-11-01T00:00:00+00:00",
                    "snapshot_sha256": "b" * 64,
                    "draft": {"title": "Scored paper"},
                    "generation": {},
                    "validation_warnings": [],
                },
                b"%PDF-fixture",
            )
            auth = {"identity": "test-binding", "mode": "api_key", "token": "test-token"}
            calls = 0
            auth_calls = 0
            score_saved = asyncio.Event()

            async def delayed_second_auth():
                nonlocal auth_calls
                auth_calls += 1
                if auth_calls == 2:
                    await score_saved.wait()
                return auth

            async def provider(*args: object, **kwargs: object):
                nonlocal calls
                calls += 1
                return project_judgment(), "mock"

            save_score = paper_scores._save_score

            def save_and_signal(
                score_path: str, saved_paper_id: str, score: dict[str, Any]
            ) -> dict[str, Any]:
                saved = save_score(score_path, saved_paper_id, score)
                score_saved.set()
                return saved

            with (
                patch("sigma.openai_connection.auth_context", new=delayed_second_auth),
                patch(
                    "sigma.proposals.configuration",
                    new=AsyncMock(
                        return_value={
                            "available": True,
                            "model": "test",
                            "reasoning_effort": "medium",
                        }
                    ),
                ),
                patch.object(paper_scores, "_context", return_value={"pdf": "fixture"}),
                patch.object(paper_scores, "_save_score", new=save_and_signal),
                patch.object(papers, "_provider_structured", new=provider),
            ):
                first, stale_reader = await asyncio.gather(
                    paper_scores.score_paper(str(path), paper_id, "test-binding", view.project.id),
                    paper_scores.score_paper(str(path), paper_id, "test-binding", view.project.id),
                )
            assert first == stale_reader
            assert calls == 1
            assert papers.list_papers(str(path))[0]["score"] == first

    asyncio.run(scenario())


def _score_in_separate_worker(
    path: str,
    paper_id: str,
    project_id: str,
    start: Any,
    calls: Any,
    results: Any,
) -> None:
    """Separate process: real score_paper() route with a fake billable provider."""
    auth = {"identity": "test-binding", "mode": "api_key", "token": "test-token"}

    async def provider(*_args: object, **_kwargs: object):
        with calls.get_lock():
            calls.value += 1
        # Force the other process to contend on the same persisted paper.
        await asyncio.sleep(0.35)
        return project_judgment(), "mock"

    try:
        assert start.wait(timeout=10)
        with (
            patch("sigma.openai_connection.auth_context", new=AsyncMock(return_value=auth)),
            patch(
                "sigma.proposals.configuration",
                new=AsyncMock(
                    return_value={
                        "available": True,
                        "model": "test",
                        "reasoning_effort": "medium",
                    }
                ),
            ),
            patch.object(paper_scores, "_context", return_value={"pdf": "fixture"}),
            patch.object(papers, "_provider_structured", new=provider),
        ):
            scored = asyncio.run(
                paper_scores.score_paper(path, paper_id, "test-binding", project_id)
            )
        results.put(("ok", scored["total"]))
    except Exception as exc:  # noqa: BLE001 - report worker failure to the parent process
        results.put(("error", repr(exc)))


def test_scoring_is_single_flight_across_processes_and_legacy_json() -> None:
    """Two independent workers must never send two paid scoring requests."""
    context = multiprocessing.get_context("fork")
    for suffix in (".sigma", ".json"):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / ("score-workers" + suffix)
            view = initialize_project(path, "Scoring workers", "Evaluate the same paper once.")
            paper_id = "1" * 32
            papers._save(
                str(path),
                {
                    "schema_version": 1,
                    "paper_id": paper_id,
                    "project_id": view.project.id,
                    "created_at": "2026-11-01T00:00:00+00:00",
                    "snapshot_sha256": "c" * 64,
                    "draft": {"title": "One PDF, one score"},
                    "generation": {},
                    "validation_warnings": [],
                },
                b"%PDF-fixture",
            )
            start = context.Event()
            calls = context.Value("i", 0)
            results = context.Queue()
            workers = [
                context.Process(
                    target=_score_in_separate_worker,
                    args=(str(path), paper_id, view.project.id, start, calls, results),
                )
                for _ in range(2)
            ]
            try:
                for worker in workers:
                    worker.start()
                start.set()
                for worker in workers:
                    worker.join(timeout=20)
                assert all(worker.exitcode == 0 for worker in workers)
                assert [results.get(timeout=3) for _ in workers] == [
                    ("ok", 76),
                    ("ok", 76),
                ]
                assert calls.value == 1, "both workers dispatched scoring evaluation"
                saved = papers.get_paper(str(path), paper_id, include_tex=False)
                durable = paper_scores.cached_score(saved)
                assert durable is not None and durable["total"] == 76
            finally:
                for worker in workers:
                    if worker.is_alive():
                        worker.terminate()
                    worker.join(timeout=2)
                results.close()


def test_rubric_omits_stale_scores() -> None:
    sha = hashlib.sha256(b"paper").hexdigest()
    score = paper_scores._make_score(judgment(), sha)
    obsolete = copy.deepcopy(score)
    obsolete["rubric_version"] = 2
    assert paper_scores.cached_score({"pdf_sha256": sha, "score": obsolete}) is None
    assert paper_scores.cached_score({"pdf_sha256": sha, "score": score}) == score


def test_score_write_preserves_archived_paper_snapshot() -> None:
    with TemporaryDirectory() as temp:
        path = Path(temp) / "score-archive.sigma"
        view = initialize_project(path, "Score archive", "Evaluate an archived paper.")
        paper_id = "f" * 32
        snapshot = {
            "schema": "sigma-paper-evidence-v2",
            "project_id": view.project.id,
            "sources": [
                {"id": "project:" + view.project.id, "kind": "project", "data": {"title": "Test"}}
            ],
        }
        digest = hashlib.sha256(papers._json(snapshot)).hexdigest()
        papers._save(
            str(path),
            {
                "schema_version": 1,
                "paper_id": paper_id,
                "project_id": view.project.id,
                "created_at": "2026-11-04T00:00:00+00:00",
                "snapshot_sha256": digest,
                "snapshot": snapshot,
                "draft": {"title": "Score archive"},
                "generation": {},
                "validation_warnings": [],
            },
            b"%PDF-score-archive",
        )
        original = papers.get_paper(str(path), paper_id)
        score = paper_scores._make_score(judgment(), original["pdf_sha256"])
        paper_scores._save_score(str(path), paper_id, score)
        saved = json.loads(
            (papers._paper_dir(str(path), create=False) / f"{paper_id}.json").read_text()
        )
        assert saved["snapshot_ref"] == digest and "snapshot" not in saved
        assert papers.get_paper(str(path), paper_id)["score"] == score
        assert papers.get_pdf(str(path), paper_id) == b"%PDF-score-archive"


def test_native_reader_disposition_and_transfer() -> None:
    """Real scoring route, immutable saved PDF, mocked existing provider only."""
    from sigma import project_transfer

    async def exercise(status: str, check: str, expected: str) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "reader.sigma"
            view = initialize_project(path, "Compare methods", "Compare two methods.")
            paper_id = "a" * 32
            snapshot, digest = papers._snapshot(str(path))
            pdf = (Path(__file__).parent / "fixtures/sigma-valid-sample-paper.pdf").read_bytes()
            papers._save(
                str(path),
                {
                    "schema_version": 1,
                    "paper_id": paper_id,
                    "project_id": view.project.id,
                    "created_at": "2026-11-01T00:00:00+00:00",
                    "snapshot_sha256": digest,
                    "snapshot": snapshot,
                    "draft": {"title": "Saved comparison"},
                    "generation": {},
                    "validation_warnings": [],
                },
                pdf,
            )
            calls = 0

            async def dispatch(value, _auth, _config, **kwargs):
                nonlocal calls
                calls += 1
                packet = json.loads(
                    papers._provider_input_text(value, kwargs["schema_name"], kwargs["max_input_bytes"])
                )
                assert packet["commissioned_intent"]["problem"] == "Compare two methods."
                assert packet["guidance_status"] == "not_recorded"
                assert packet["pdf"]["pages"][0]["page"] == 1
                assert paper_acceptance.INSTRUCTIONS in kwargs["instructions"]
                assert kwargs["schema_name"] == "sigma_paper_score_v4"
                return project_judgment(status=status, check=check), "mock"

            auth = {"identity": "fixture", "mode": "api_key", "token": "fixture"}
            with (
                patch("sigma.openai_connection.auth_context", new=AsyncMock(return_value=auth)),
                patch(
                    "sigma.proposals.configuration",
                    new=AsyncMock(
                        return_value={
                            "available": True,
                            "model": "fixture",
                            "reasoning_effort": "medium",
                        }
                    ),
                ),
                patch.object(papers, "_provider_structured", new=dispatch),
            ):
                score = await paper_scores.score_paper(
                    str(path), paper_id, "fixture", view.project.id
                )
                assert score["editorial_assessment"]["disposition"] == expected
                assert score["editorial_assessment"]["research_completeness"] == "partial"
                assert score["total"] == (69 if expected == "material_failure" else 76)
                assert calls == 1
                again = await paper_scores.score_paper(
                    str(path), paper_id, "fixture", view.project.id
                )
                assert again == score and calls == 1
            assert papers.get_pdf(str(path), paper_id) == pdf
            exported = json.loads(project_transfer.export_project(path))
            destination = Path(directory) / "imported.sigma"
            project_transfer.import_project(exported, destination)
            imported = papers.get_paper(str(destination), paper_id)
            assert imported["score"] == score
            assert papers.get_pdf(str(destination), paper_id) == pdf

    for case in (
        ("evasive", "met", "material_failure"),
        ("partial", "met", "useful_partial"),
        ("unsupported", "met", "material_failure"),
        ("direct", "unmet", "material_failure"),
        ("direct", "met", "useful"),
        ("unverified", "met", "unverified"),
    ):
        asyncio.run(exercise(*case))


def main() -> None:
    test_native_reader_disposition_and_transfer()
    test_scoring_weights_and_normalized_total()
    test_score_bounds_and_best_known_only()
    test_score_persists_per_version_and_deleted_highest_falls_back()
    test_scoring_is_single_flight_and_cache_hit_avoids_provider()
    test_stale_scoring_request_rechecks_cache_after_authentication_wait()
    test_scoring_is_single_flight_across_processes_and_legacy_json()
    test_rubric_omits_stale_scores()
    test_score_write_preserves_archived_paper_snapshot()
    print("PASS paper scoring weights, cache, persistence, concurrent evaluation, and invalidation")


if __name__ == "__main__":
    main()


def test_standalone_score_format_and_input_validation() -> None:
    from sigma.standalone_paper_score import format_score, read_pdf

    score = paper_scores._make_score(judgment(), "a" * 64)
    output = format_score(score, filename="example.pdf", model="test-model", effort="high")
    assert "example.pdf" in output
    assert "test-model / high" in output
    assert "Research rigor and correctness" in output
    assert "30%" in output
    assert "20.40" in output
    assert "Weighted total: 76/100" in output
    assert "No SIGMA research archive" in output

    with TemporaryDirectory() as directory:
        path = Path(directory) / "paper.pdf"
        path.write_bytes(b"not a PDF")
        try:
            read_pdf(str(path))
        except ProjectError as exc:
            assert "not a PDF" in str(exc)
        else:
            raise AssertionError("Accepted a non-PDF input")
        link = Path(directory) / "link.pdf"
        link.symlink_to(path)
        try:
            read_pdf(str(link))
        except ProjectError as exc:
            assert "symlink" in str(exc)
        else:
            raise AssertionError("Accepted a symlink PDF")


def test_standalone_scoring_reuses_provider_and_rubric() -> None:
    from sigma import standalone_paper_score

    with TemporaryDirectory() as directory:
        path = Path(directory) / "paper.pdf"
        path.write_bytes(b"%PDF-1.7 minimal test stub")
        config = {
            "available": True,
            "model": "test-model",
            "reasoning_effort": "high",
        }

        async def fake_provider(context, binding, received_config, **kwargs):
            assert context == {"pdf": {"page_count": 1}, "saved_research_excerpts": []}
            assert kwargs["instructions"] == paper_scores.INSTRUCTIONS
            assert kwargs["response_model"] is paper_scores.PaperJudgment
            assert kwargs["schema_name"] == "sigma_paper_score_v3"
            return judgment(), "test-model"

        with (
            patch.object(standalone_paper_score, "auth_context", new_callable=AsyncMock) as auth,
            patch.object(
                standalone_paper_score, "configuration", new_callable=AsyncMock
            ) as settings,
            patch.object(standalone_paper_score.memory_guard, "require_capacity"),
            patch.object(
                paper_scores,
                "_context",
                return_value={"pdf": {"page_count": 1}, "saved_research_excerpts": []},
            ),
            patch.object(papers, "_provider_structured", side_effect=fake_provider),
        ):
            auth.return_value = {"identity": "test", "token": "unused", "mode": "api_key"}
            settings.return_value = config
            result, model, effort = asyncio.run(standalone_paper_score.score_file(str(path)))
        assert result["total"] == 76
        assert model == "test-model"
        assert effort == "high"
