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

import httpx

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
    *,
    status: str = "unverified",
    check: str = "met",
    completeness: str = "partial",
    problem: str = "Compare two methods.",
    anchor: str = "Comparison.",
    anchor_offset: int = 0,
) -> paper_scores.ProjectPaperJudgment:
    value = judgment().model_dump()
    assessment: dict[str, Any] = {
        field: {
            "status": "met",
            "material": False,
            "anchors": [],
            "explanation": "The rendered material was assessed.",
        }
        for field in paper_acceptance.CHECK_FIELDS
    }
    assessment["material_uncertainty"]["status"] = check
    assessment["material_uncertainty"]["material"] = check == "unmet"
    if check == "unmet":
        assessment["material_uncertainty"]["anchors"] = [
            {"page": 1, "start_offset": anchor_offset, "excerpt": anchor}
        ]
    assessment["research_completeness"] = completeness
    assessment["material_coverage"] = "sufficient_for_scoped_review"
    assessment["coverage_explanation"] = "The sampled text supports a scoped reader assessment."
    assessment["questions"] = (
        []
        if status == "unverified"
        else [
            {
                "source_field": "problem",
                "start_offset": 0,
                "excerpt": problem,
                "status": status,
                "pages": [1],
                "anchors": [{"page": 1, "start_offset": anchor_offset, "excerpt": anchor}],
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
            attempt = {
                "provider": "vertex",
                "model": "fixture-gemini",
                "effort": "high",
                "attempt_id": "score-attempt",
            }

            async def provider(*args: object, **kwargs: object):
                nonlocal calls
                calls += 1
                usage = kwargs["usage_sink"]
                assert isinstance(usage, dict)
                usage["accepted_attempt"] = attempt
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
                assert first["provider_attempt"] == attempt
                durable = papers._read_one(str(path), paper_id)
                assert durable["score"]["provider_attempt"] == attempt
                malformed = {**durable["score"], "provider_attempt": {"invalid": True}}
                recovered = paper_scores.validate_score(malformed, durable["pdf_sha256"], durable)
                assert recovered is not None and "provider_attempt" not in recovered
                third = await paper_scores.score_paper(
                    str(path), paper_id, "test-binding", view.project.id
                )
                assert third == first and calls == 1
                assert papers.list_papers(str(path))[0]["score"]["total"] == first["total"]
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
                score_path: str,
                saved_paper_id: str,
                score: dict[str, Any],
                *,
                expected_project_id: str | None = None,
            ) -> dict[str, Any]:
                saved = save_score(
                    score_path, saved_paper_id, score, expected_project_id=expected_project_id
                )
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
            assert papers.list_papers(str(path))[0]["score"]["total"] == first["total"]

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
                durable = saved["score"]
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


def _fixture_pdf(lines: list[str], extra_pages: list[list[str]] | None = None) -> bytes:
    """Minimal real PDF with selectable, positioned ASCII manuscript text."""
    pages = [lines, *(extra_pages or [])]
    kids = " ".join(f"{4 + 2 * index} 0 R" for index in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for index, page_lines in enumerate(pages):
        stream = b"BT /F1 11 Tf 48 740 Td 16 TL\n"
        for line in page_lines:
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream += f"({escaped}) Tj T*\n".encode("ascii")
        stream += b"ET\n"
        content_id = 5 + 2 * index
        objects.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
            ).encode()
        )
        objects.append(
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"endstream"
        )
    pdf = b"%PDF-1.4\n"
    offsets = []
    for index, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += f"{index} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(pdf)
    pdf += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    pdf += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    pdf += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    ).encode()
    return pdf


def test_native_reader_disposition_and_transfer() -> None:
    """Real scoring route, distinct rendered PDF content, one mocked response per case."""
    from sigma import project_transfer

    async def exercise(
        kind: str, problem: str, lines: list[str], status: str, check: str, expected: str
    ) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "reader.sigma"
            view = initialize_project(path, "Reader assessment", problem, research_mode=kind)
            paper_id = "a" * 32
            snapshot, digest = papers._snapshot(str(path))
            # This fixture covers the historical no-guide scoring path even
            # after canonical authoring snapshots start carrying the guide.
            snapshot.pop("editorial_guide", None)
            digest = hashlib.sha256(papers._json(snapshot)).hexdigest()
            # A literal project identity within frozen intent must not be
            # silently reinterpreted after an independent project copy.
            if kind == "physics":
                problem += f" Original reference {view.project.id}."
                snapshot["sources"][0]["data"]["problem"] = problem
                digest = hashlib.sha256(papers._json(snapshot)).hexdigest()
            pdf = _fixture_pdf(lines)
            papers._save(
                str(path),
                {
                    "schema_version": 1,
                    "paper_id": paper_id,
                    "project_id": view.project.id,
                    "created_at": "2026-11-01T00:00:00+00:00",
                    "snapshot_sha256": digest,
                    "snapshot": snapshot,
                    "draft": {"title": "Saved assessment"},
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
                    papers._provider_input_text(
                        value, kwargs["schema_name"], kwargs["max_input_bytes"]
                    )
                )
                assert packet["commissioned_intent"]["problem"] == problem
                assert packet["commissioned_intent"]["investigation_type"] == kind
                assert packet["guidance_status"] == "not_recorded"
                assert packet["canonical_guide_compliance"] == "unverified"
                page = packet["pdf"]["pages"][0]
                assert page["page"] == 1
                assert lines[0] in page["text"]
                instructions = kwargs["instructions"]
                assert paper_acceptance.INSTRUCTIONS in instructions
                assert (
                    "requested deliverables take precedence over investigation_type" in instructions
                )
                assert "not mandatory section lists" in instructions
                assert "A proof requires valid, precise logical steps" in instructions
                assert "An explanation requires an accurate, coherent account" in instructions
                assert "An interpretive work requires a defensible reading" in instructions
                assert "decision-oriented work requires useful, supported" in instructions
                assert "a definitive recommendation unsupported by evidence" in instructions
                assert kwargs["schema_name"] == "sigma_paper_score_v4"
                return project_judgment(
                    status=status,
                    check=check,
                    problem=problem,
                    anchor=lines[0],
                    anchor_offset=page["text"].index(lines[0]),
                ), "mock"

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
                assert score["weighted_total"] == 76
                assert score["total"] == (69 if expected == "material_failure" else 76)
                assert calls == 1
                again = await paper_scores.score_paper(
                    str(path), paper_id, "fixture", view.project.id
                )
                assert again == score and calls == 1
            assert papers.get_pdf(str(path), paper_id) == pdf
            exported = json.loads(project_transfer.export_project(path))
            restored_path = Path(directory) / "restored.sigma"
            project_transfer.import_project(exported, restored_path, independent=False)
            assert papers.get_paper(str(restored_path), paper_id)["score"] == score
            listing_score = papers.list_papers(str(path))[0]["score"]
            assert "evaluation_receipt" not in listing_score
            assert "questions" not in listing_score["editorial_assessment"]
            destination = Path(directory) / "imported.sigma"
            project_transfer.import_project(exported, destination)
            imported = papers.get_paper(str(destination), paper_id)
            # Independent identity rebasing changes the frozen snapshot. The
            # original receipt remains archived but is not a current v4 score.
            assert imported["score"] is None
            archived = papers._read_one(str(destination), paper_id)["score"]
            assert "evaluation_receipt" not in score
            assert (
                archived["evaluation_receipt"]
                == papers._read_one(str(path), paper_id)["score"]["evaluation_receipt"]
            )
            assert imported["score_status"] == "stale"
            assert papers.get_pdf(str(destination), paper_id) == pdf
            if kind == "physics":
                imported_problem = paper_acceptance.commissioned_intent(imported)["problem"]
                assert view.project.id not in imported_problem
                assert imported_problem != problem

    for case in (
        (
            "engineering",
            "Compare two methods.",
            ["Both methods were investigated.", "The process followed three stages."],
            "evasive",
            "met",
            "material_failure",
        ),
        (
            "engineering",
            "Compare two methods.",
            ["Method A is cheaper in the measured cases.", "Durability remains unmeasured."],
            "partial",
            "met",
            "useful_partial",
        ),
        (
            "biology",
            "Does treatment increase growth?",
            ["Treatment always increases growth.", "No experimental observations were made."],
            "unsupported",
            "met",
            "material_failure",
        ),
        (
            "physics",
            "Report measurement uncertainty.",
            ["The observed speed was 3 metres per second.", "No uncertainty is stated."],
            "direct",
            "unmet",
            "material_failure",
        ),
        (
            "mathematical",
            "Prove that the sum of two even integers is even.",
            ["Let a = 2m and b = 2n, for integers m and n.", "a + b = 2(m + n), hence even."],
            "direct",
            "met",
            "useful",
        ),
        (
            "mathematical",
            "Explain why the sum of two even integers is even to a beginner.",
            ["An even number is made of pairs.", "Joining two sets of pairs still gives pairs."],
            "direct",
            "met",
            "useful",
        ),
        (
            "philosophy",
            "Interpret the difference between a valid argument and a sound argument.",
            ["Validity concerns the inference.", "Soundness also requires true premises."],
            "direct",
            "met",
            "useful",
        ),
        (
            "economics",
            "Explain the trade-offs between two public library funding models.",
            ["A fixed allocation aids planning.", "Donations vary and may not cover fixed costs."],
            "conditional",
            "met",
            "useful_partial",
        ),
        (
            "economics",
            "Identify the better funding model using the available evidence.",
            ["Costs of both models are unknown.", "Neither can yet be ranked by cost."],
            "explicit_gap",
            "met",
            "useful_partial",
        ),
        (
            "philosophy",
            "Interpret the author's argument using the supplied text.",
            ["The author unquestionably endorses the claim.", "No passage supports this reading."],
            "unsupported",
            "met",
            "material_failure",
        ),
        (
            "default",
            "Describe the appropriate reporting convention.",
            ["The requested guidance was unavailable.", "No convention is claimed."],
            "unverified",
            "met",
            "unverified",
        ),
    ):
        asyncio.run(exercise(*case))


def test_reader_locators_late_intent_and_budget() -> None:
    """No complete disposition from omitted, fabricated, or duplicate locators."""
    original = "Compare two methods. Also report the cost."
    packet: dict[str, Any] = {
        "commissioned_intent": {"problem": original},
        "pdf": {"page_count": 1, "pages": [{"page": 1, "text": "Comparison."}]},
    }
    result = project_judgment(status="direct").reader_assessment
    assert paper_acceptance.assessment_result(result, packet)["disposition"] == "unverified"
    value = result.model_dump()
    value["questions"][0]["excerpt"] = original
    value["questions"][0]["pages"] = [9]
    invalid = paper_acceptance.ReaderAssessment.model_validate(value)
    assert paper_acceptance.assessment_result(invalid, packet)["disposition"] == "unverified"
    value["questions"][0]["pages"] = [1]
    value["questions"].append(dict(value["questions"][0]))
    duplicate = paper_acceptance.ReaderAssessment.model_validate(value)
    assert paper_acceptance.assessment_result(duplicate, packet)["disposition"] == "unverified"
    value["questions"].pop()
    score = paper_scores._make_project_score(
        paper_scores.ProjectPaperJudgment.model_validate(
            {**judgment().model_dump(), "reader_assessment": value}
        ),
        "a" * 64,
        packet,
    )
    assert score["editorial_assessment"]["disposition"] == "useful"
    assert score["editorial_assessment"]["coverage_status"] == "unverified"
    assert not paper_scores.quality_eligible(score)
    tampered = copy.deepcopy(score)
    tampered["editorial_assessment"]["questions"][0]["status"] = "unsupported"
    assert paper_scores.validate_score(tampered, "a" * 64) is None
    tampered = copy.deepcopy(score)
    tampered["editorial_assessment"]["questions"][0]["anchors"][0]["excerpt"] = "Fabricated"
    assert paper_scores.validate_score(tampered, "a" * 64) is None
    tampered = copy.deepcopy(score)
    tampered["editorial_assessment"]["questions"][0]["start_offset"] = 99
    assert paper_scores.validate_score(tampered, "a" * 64) is None
    bad_anchor = copy.deepcopy(value)
    bad_anchor["questions"][0]["anchors"][0]["excerpt"] = "Not on the page"
    invalid = paper_acceptance.ReaderAssessment.model_validate(bad_anchor)
    assert paper_acceptance.assessment_result(invalid, packet)["disposition"] == "unverified"
    empty_page = copy.deepcopy(packet)
    empty_page["pdf"]["pages"][0]["text"] = ""
    assert (
        paper_acceptance.assessment_result(
            paper_acceptance.ReaderAssessment.model_validate(value), empty_page
        )["disposition"]
        == "unverified"
    )
    incomplete_page = copy.deepcopy(packet)
    incomplete_page["pdf"]["pages"][0]["truncated"] = True
    partial = paper_acceptance.assessment_result(
        paper_acceptance.ReaderAssessment.model_validate(value), incomplete_page
    )
    assert partial["coverage_status"] == "unverified"
    ordinary = copy.deepcopy(value)
    ordinary["voice_and_style"]["status"] = "unmet"
    ordinary_judgment = paper_acceptance.ReaderAssessment.model_validate(ordinary)
    assert paper_acceptance.assessment_result(ordinary_judgment, packet)["disposition"] == "useful"

    long_intent = "a" * 19_000 + "late material question"
    oversized: dict[str, Any] = {
        "commissioned_intent": {"problem": long_intent},
        "saved_research_excerpts": [{"text": "x" * 40_000} for _ in range(6)],
        "pdf": {"page_count": 1, "pages": [{"page": 1, "text": "evidence"}]},
    }
    fitted = paper_acceptance.fit_packet(oversized)
    assert fitted["commissioned_intent"]["problem"] == long_intent
    assert fitted["evaluation_budget_omissions"]["saved_research_excerpts"] > 0
    assert len(papers._provider_input_text(fitted, "sigma_paper_score_v4", 180_000)) <= 180_000
    try:
        paper_acceptance.fit_packet({"commissioned_intent": {"problem": "é" * 100_000}})
    except ProjectError as exc:
        assert "remains unverified" in str(exc)
    else:
        raise AssertionError("Mandatory intent was silently truncated")


def test_multipage_sampling_and_explicit_gap() -> None:
    """Use actual PDF extraction; never infer an omission from unsampled pages."""
    pdf = _fixture_pdf(
        ["Method A is measured; durability remains unknown."],
        [[f"Page {number}: the process was repeated."] for number in range(2, 30)],
    )
    record: dict[str, Any] = {
        "snapshot": {
            "sources": [
                {
                    "kind": "project",
                    "id": "project:p",
                    "data": {"problem": "Compare two methods."},
                }
            ]
        }
    }
    packet = paper_scores._project_context(record, pdf)
    assert packet["pdf"]["page_count"] == 29
    assert packet["pdf"]["additional_pages_omitted"] == 5
    assert "Method A is measured" in packet["pdf"]["pages"][0]["text"]
    result = project_judgment(
        status="explicit_gap",
        anchor="durability remains unknown.",
        anchor_offset=packet["pdf"]["pages"][0]["text"].index("durability remains unknown."),
    ).reader_assessment
    assessment = paper_acceptance.assessment_result(result, packet)
    assert assessment["disposition"] == "useful_partial"
    assert assessment["coverage"]["rendered_text"] == "incomplete"
    assert assessment["coverage_status"] == "unverified"
    packet["guidance_status"] = "delivered"
    packet["saved_research_evidence_sampled"] = True
    scoped = paper_scores._make_project_score(
        paper_scores.ProjectPaperJudgment.model_validate(
            {**judgment().model_dump(), "reader_assessment": result.model_dump()}
        ),
        "b" * 64,
        packet,
    )
    assert paper_scores.quality_eligible(scoped)
    assert scoped["editorial_assessment"]["coverage"]["rendered_text"] == "incomplete"
    insufficient = result.model_copy(deep=True)
    insufficient.material_coverage = "insufficient"
    assert (
        paper_acceptance.assessment_result(insufficient, packet)["coverage_status"] == "unverified"
    )
    packet["initial_sampling_limits"]["publication_requirement_reconciliation_omitted"] = 1
    assert paper_acceptance.assessment_result(result, packet)["coverage_status"] == "unverified"
    evasive = result.model_copy(deep=True)
    evasive.questions[0].status = "evasive"
    assert paper_acceptance.assessment_result(evasive, packet)["disposition"] == "unverified"


def test_retained_scientific_samples_after_budget_trim() -> None:
    """Actual archive sampling, serializer, receipt replay and display projections."""
    pdf = _fixture_pdf(["Method A is measured; durability remains unknown."])
    snapshot = {
        "sources": [
            {
                "kind": "project",
                "id": "project:p",
                "data": {"problem": "Compare two methods."},
            },
            {"kind": "session", "id": "session:a", "data": {"finding": "A" * 1550}},
            {"kind": "artifact", "id": "artifact:b", "data": {"finding": "B" * 1550}},
        ]
    }
    record: dict[str, Any] = {
        "snapshot": snapshot,
        "snapshot_sha256": hashlib.sha256(papers._json(snapshot)).hexdigest(),
        "pdf_sha256": hashlib.sha256(pdf).hexdigest(),
    }
    original = paper_scores._project_context(record, pdf)
    assert original["saved_research_evidence_sampled"] is True
    # The actual canonical resource is tested after Orange lands. Here the
    # same scoped policy state isolates the sampler from the pending guide.
    original["guidance_status"] = "delivered"
    original["saved_research_source_inventory"] = []
    result = project_judgment(
        status="explicit_gap",
        anchor="durability remains unknown.",
        anchor_offset=original["pdf"]["pages"][0]["text"].index("durability remains unknown."),
    )
    # Size against the actual serializer. Mandatory packet bytes do not
    # depend on the research excerpts; choose bounds with ample headroom
    # for the omission diagnostics and final count updates.
    empty = copy.deepcopy(original)
    empty["saved_research_excerpts"] = []
    empty_size = len(papers._json(empty))
    for allowance, expected in ((1800, True), (250, False)):
        packet = copy.deepcopy(original)
        with patch.object(paper_acceptance, "MAX_SCORE_INPUT_BYTES", empty_size + allowance):
            paper_acceptance.fit_packet(packet)
        assert packet["evaluation_budget_omissions"]["saved_research_excerpts"] > 0
        assert packet["saved_research_evidence_sampled"] is expected
        assert (
            paper_acceptance.has_scientific_samples(packet["saved_research_excerpts"]) is expected
        )
        score = paper_scores._make_project_score(result, record["pdf_sha256"], packet)
        assert paper_scores.quality_eligible(score) is expected
        assert score["editorial_assessment"]["coverage"]["research_evidence"] == "incomplete"
        saved = {**record, "score": score}
        detailed = paper_scores.score_projection(saved)
        listing = paper_scores.score_projection(saved, listing=True)
        assert detailed is not None and listing is not None
        assert "evaluation_receipt" not in detailed and "evaluation_receipt" not in listing
        assert paper_scores.quality_eligible(listing) is expected
        summary = {"pdf_available": True, "pdf_sha256": record["pdf_sha256"], "score": listing}
        assert paper_scores.best_score([summary]) == (score["total"] if expected else None)


def test_combined_writer_archive_and_reader_score() -> None:
    """Exercise real publication persistence, domain lineage and native scoring dispatch."""
    from sigma import editorial_guide, paper_writing_sources, research_method_sources

    if __package__:
        from .papers_part1 import draft
    else:
        from papers_part1 import draft

    async def exercise() -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "combined.sigma"
            problem = "Compare two methods."
            view = initialize_project(
                path, "Method comparison", problem, research_mode="engineering"
            )
            package, _ = papers._snapshot(str(path))
            guide = editorial_guide.frozen_snapshot()
            assert package["editorial_guide"] == guide
            source_id = package["sources"][0]["id"]
            method_rows = []
            for index in range(3):
                excerpt = f"Method convention {index}: ".ljust(3500, "m")
                digest = hashlib.sha256(excerpt.encode()).hexdigest()
                method_rows.append(
                    {
                        "id": f"method-{index}",
                        "url": f"https://example.org/method/{index}",
                        "method_candidate": "selected",
                        "retrieval": {
                            "status": "retrieved",
                            "excerpt": excerpt,
                            "excerpt_sha256": digest,
                            "content_sha256": digest,
                            "excerpt_truncated": True,
                        },
                    }
                )
            methodology: dict[str, Any] = {"sources": method_rows}
            methodology["sha256"] = research_method_sources.methodology_digest(methodology)
            session_id = "session:reader-fixture"
            package["sources"].append(
                {
                    "id": session_id,
                    "kind": "session",
                    "data": {
                        "investigation_type": "engineering",
                        "created_at": "2026-11-01T00:00:00+00:00",
                        "reasoning_steps": ["Method A is measured; durability remains unknown."],
                        "research_method_sources": methodology,
                    },
                }
            )
            writing_sources = []
            reference_rows = []
            for index in range(3):
                url = f"https://example.org/writing/{index}"
                excerpt = f"Writing convention {index}: ".ljust(3500, "w")
                writing_sources.append(
                    {
                        "title": f"Writing convention {index}",
                        "url": url,
                        "tier": "discipline",
                        "type": "engineering",
                        "branch": "general",
                        "excerpt": excerpt,
                        "sha256": hashlib.sha256(excerpt.encode()).hexdigest(),
                        "reference_set_sha256": "b" * 64,
                    }
                )
                reference_rows.extend(
                    [
                        {"url": url, "status": "selected_bounded_excerpt"},
                        {"url": url + "/denied", "status": "access_denied"},
                    ]
                )
            audit = {
                "configured_count": 7,
                "snapshot_omitted_count": 1,
                "filtered_or_capped_count": 0,
                "references": reference_rows,
            }
            assert paper_writing_sources.valid_selection_diagnostics(audit)
            authored = draft(source_id)
            authored = authored.model_copy(
                update={
                    "sections": [
                        authored.sections[0].model_copy(
                            update={
                                "paragraphs": ["Method A is measured; durability remains unknown."]
                            }
                        ),
                        *authored.sections[1:],
                    ],
                    "intent_coverage": [
                        papers.PaperIntentItem(
                            source_field="problem",
                            excerpt=problem,
                            start_offset=0,
                            status="partial",
                            section_numbers=[1],
                        )
                    ],
                }
            )
            pdf = _fixture_pdf(
                ["Method A is measured; durability remains unknown."],
                [[f"Page {number}: the exploratory record."] for number in range(2, 30)],
            )
            auth = {"identity": "fixture", "mode": "api_key", "token": "fixture"}
            config = {
                "available": True,
                "binding": "fixture",
                "model": "fixture-model",
                "reasoning_effort": "medium",
            }
            author_calls = 0
            score_calls = 0

            async def select(_project, _previous, *, diagnostics, **_kwargs):
                diagnostics.update(copy.deepcopy(audit))
                return copy.deepcopy(writing_sources), "selected"

            async def author(value, *_args):
                nonlocal author_calls
                author_calls += 1
                assert editorial_guide.instructions(value).endswith(guide["markdown"])
                assert (
                    value["domain_guidance_delivery"]["publication"]["selection_status_counts"][
                        "access_denied"
                    ]
                    == 3
                )
                return authored, config["model"]

            async def proofread(tex, *_args, **_kwargs):
                return tex, {
                    "status": "complete",
                    "corrections": [],
                    "diagnostics": [],
                    "provider_calls_attempted": 0,
                    "ai_performed": True,
                    "elapsed_seconds": 0,
                }

            from editorial_fixture import EditorialFixture

            editorial_fixture = EditorialFixture()

            async def dispatch(value, _auth, _config, **kwargs):
                nonlocal score_calls
                editorial = editorial_fixture.respond(value, **kwargs)
                if editorial is not None:
                    return editorial
                assert kwargs["schema_name"] == "sigma_paper_score_v4"
                score_calls += 1
                assert kwargs["instructions"].endswith(guide["markdown"])
                packet = json.loads(
                    papers._provider_input_text(
                        value, kwargs["schema_name"], kwargs["max_input_bytes"]
                    )
                )
                assert packet["guidance_status"] == "delivered"
                assert packet["editorial_guide_lineage"]["sha256"] == guide["sha256"]
                assert packet["commissioned_intent"]["problem"] == problem
                assert packet["saved_research_evidence_sampled"]
                domain = packet["domain_guidance_delivery"]
                assert domain["publication"]["selection_status_counts"]["access_denied"] == 3
                assert domain["publication"]["snapshot_omitted_count"] == 1
                assert (
                    domain["publication"]["selected_source_lineage"][0]["excerpt_sha256"]
                    == (writing_sources[0]["sha256"])
                )
                assert domain["research_methodology"]["status"] == "bounded_excerpts"
                assert domain["research_methodology"]["eligible_excerpts_omitted"] > 0
                assert packet["paper_writing_methodology"]
                assert packet["pdf"]["additional_pages_omitted"] == 5
                anchor = "durability remains unknown."
                return project_judgment(
                    status="explicit_gap",
                    anchor=anchor,
                    anchor_offset=packet["pdf"]["pages"][0]["text"].index(anchor),
                ), config["model"]

            with (
                patch.object(papers, "auth_context", new=AsyncMock(return_value=auth)),
                patch.object(papers, "configuration", new=AsyncMock(return_value=config)),
                patch("sigma.openai_connection.auth_context", new=AsyncMock(return_value=auth)),
                patch("sigma.proposals.configuration", new=AsyncMock(return_value=config)),
                patch.object(paper_writing_sources, "select", new=select),
                patch.object(
                    papers, "_publication_compiler_has_writing_headroom", return_value=False
                ),
                patch.object(papers, "_provider", new=author),
                patch.object(papers, "_provider_structured", new=dispatch),
                patch.object(papers, "_proofread_tex", new=proofread),
                patch.object(papers, "_compile_pdf", return_value=pdf),
            ):
                published = await papers.generate(
                    str(path), "fixture", view.project.id, frozen_snapshot=package
                )
                paper_id = published["paper_id"]
                record = papers._read_one(str(path), paper_id)
                assert record["snapshot"]["editorial_guide"] == guide
                assert record["generation"]["writing_source_diagnostics"] == audit
                assert record["generation"]["publication_compilation"]["status"] == "fallback"
                score = await paper_scores.score_paper(
                    str(path), paper_id, "fixture", view.project.id
                )
                assert author_calls == score_calls == 1
                assert paper_scores.quality_eligible(score)
                assert score["editorial_assessment"]["disposition"] == "useful_partial"
                assert score["editorial_assessment"]["coverage"]["rendered_text"] == "incomplete"
                assert papers.get_pdf(str(path), paper_id) == pdf
                listing = papers.list_papers(str(path))
                assert paper_scores.best_score(listing) == score["total"]
                assert papers.get_paper(str(path), paper_id)["score"] == score
                assert paper_scores.cached_score(record) is not None
                assert "evaluation_receipt" not in listing[0]["score"]

    asyncio.run(exercise())


def test_scoring_cancel_retry_and_bounded_waits() -> None:
    async def scenario() -> None:
        with TemporaryDirectory() as temporary:
            path = str(Path(temporary) / "score-recovery.sigma")
            view = initialize_project(Path(path), "Score recovery", "Preserve the published PDF.")
            paper_id = "d" * 32
            papers._save(
                path,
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
            args = (path, paper_id, "test-binding", view.project.id)
            auth = {"identity": "test-binding", "mode": "api_key", "token": "test-token"}
            entered = asyncio.Event()
            released = asyncio.Event()
            cleaned = asyncio.Event()
            calls = 0

            async def provider(*args: object, **kwargs: object):
                nonlocal calls
                calls += 1
                entered.set()
                try:
                    await released.wait()
                    return project_judgment(), "mock"
                finally:
                    cleaned.set()

            async def rejected(message: str, *, origin: str = "automatic") -> None:
                try:
                    await paper_scores.score_paper(*args, origin=origin)
                except ProjectError as exc:
                    assert message in str(exc), str(exc)
                else:
                    raise AssertionError("Scoring should have been rejected")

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
                patch.object(paper_scores, "SCORE_LEASE_WAIT_SECONDS", 0.03),
                patch.object(paper_scores, "_SCORE_POLL_SECONDS", 0.005),
            ):
                async with paper_scores._exclusive_scoring_lease(path, paper_id):
                    await rejected("still active")
                assert calls == 0
                assert paper_scores._read_attempt(path, paper_id) is None

                async def hung_auth() -> dict[str, str]:
                    await asyncio.Event().wait()
                    return auth

                with (
                    patch("sigma.openai_connection.auth_context", new=hung_auth),
                    patch.object(paper_scores, "SCORE_PREFLIGHT_SECONDS", 0.03),
                ):
                    await rejected("timed out")
                assert calls == 0
                assert paper_scores._read_attempt(path, paper_id) is None

                automatic = asyncio.create_task(paper_scores.score_paper(*args, origin="automatic"))
                await asyncio.wait_for(entered.wait(), timeout=2)
                automatic.cancel()
                await asyncio.gather(automatic, return_exceptions=True)
                assert automatic.cancelled()
                assert cleaned.is_set(), "Stop must await provider cleanup"
                receipt = paper_scores._read_attempt(path, paper_id)
                assert receipt is not None and receipt["status"] == "started"
                assert papers.get_pdf(path, paper_id) == b"%PDF-fixture"
                assert papers.get_paper(path, paper_id)["score"] is None
                await rejected("may have been billed")
                assert calls == 1

                released.set()
                score = await paper_scores.score_paper(*args)
                assert calls == 2
                assert await paper_scores.score_paper(*args, origin="automatic") == score
                assert calls == 2
                receipt = paper_scores._read_attempt(path, paper_id)
                assert receipt is not None and receipt["status"] == "persisted"

                # A separate explicit manual score must survive stopping a
                # generation waiter, with exactly one shared provider request.
                second_id = "e" * 32
                papers._save(
                    path,
                    {
                        "schema_version": 1,
                        "paper_id": second_id,
                        "project_id": view.project.id,
                        "created_at": "2026-11-01T00:00:00+00:00",
                        "snapshot_sha256": "c" * 64,
                        "draft": {"title": "Second paper"},
                        "generation": {},
                        "validation_warnings": [],
                    },
                    b"%PDF-second",
                )
                second_args = (path, second_id, "test-binding", view.project.id)
                entered.clear()
                released.clear()
                cleaned.clear()
                auto = asyncio.create_task(
                    paper_scores.score_paper(*second_args, origin="automatic")
                )
                await asyncio.wait_for(entered.wait(), timeout=2)
                manual = asyncio.create_task(paper_scores.score_paper(*second_args))
                async with asyncio.timeout(2):
                    while not any(flight.waiters == 2 for flight in paper_scores._tasks.values()):
                        await asyncio.sleep(0.005)
                auto.cancel()
                await asyncio.gather(auto, return_exceptions=True)
                assert auto.cancelled() and not cleaned.is_set()
                released.set()
                await asyncio.wait_for(manual, timeout=2)
                assert calls == 3
                assert papers.get_paper(path, second_id)["score"] is not None

    asyncio.run(scenario())


def test_score_transport_phases_across_paper_versions() -> None:
    """Real score and structured transport paths, with provider-free replies."""

    async def scenario() -> None:
        with TemporaryDirectory() as temporary:
            path = str(Path(temporary) / "score-phases.sigma")
            view = initialize_project(Path(path), "Repeated scoring", "Compare two methods.")
            reply = {
                "status": "completed",
                "model": "test",
                "output": [
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": project_judgment().model_dump_json(),
                            }
                        ],
                    }
                ],
            }
            config = {"available": True, "model": "test", "reasoning_effort": "high"}

            async def score_version(paper_id: str, personal: bool) -> None:
                papers._save(
                    path,
                    {
                        "schema_version": 1,
                        "paper_id": paper_id,
                        "project_id": view.project.id,
                        "created_at": "2026-11-01T00:00:00+00:00",
                        "snapshot_sha256": "c" * 64,
                        "draft": {"title": "Transport phase fixture"},
                        "generation": {},
                        "validation_warnings": [],
                    },
                    b"%PDF-fixture",
                )
                auth = {
                    "identity": "test-binding",
                    "mode": "chatgpt" if personal else "api_key",
                    "token": "" if personal else "fixture-token",
                    "transport": "personal_worker" if personal else "direct",
                }
                entered = asyncio.Event()
                release = asyncio.Event()
                phases: list[str] = []
                calls = 0

                async def private_response(*args: Any, **kwargs: Any):
                    nonlocal calls
                    if not personal:
                        return None
                    calls += 1
                    entered.set()
                    await release.wait()
                    return reply

                async def direct_response(request: httpx.Request) -> httpx.Response:
                    nonlocal calls
                    assert not personal, "Personal scoring must not fall back to direct HTTP"
                    assert request.method == "POST"
                    calls += 1
                    entered.set()
                    await release.wait()
                    return httpx.Response(200, json=reply)

                client = httpx.AsyncClient

                def mock_client(**kwargs: Any) -> httpx.AsyncClient:
                    return client(transport=httpx.MockTransport(direct_response), **kwargs)

                async def phase(detail: str) -> None:
                    phases.append(detail)

                expected = (
                    "Waiting for Personal scoring worker"
                    if personal
                    else "Waiting for scoring response headers"
                )
                with (
                    patch("sigma.openai_connection.auth_context", new=AsyncMock(return_value=auth)),
                    patch(
                        "sigma.proposals.configuration",
                        new=AsyncMock(return_value=config),
                    ),
                    patch.object(paper_scores, "_context", return_value={"pdf": "fixture"}),
                    patch(
                        "sigma.model_dispatch.private_response_if_selected",
                        new=private_response,
                    ),
                    patch("sigma.cloud_workspaces.enabled", return_value=False),
                    patch.object(papers.httpx, "AsyncClient", new=mock_client),
                    patch.object(paper_scores, "_SCORE_POLL_SECONDS", 0.005),
                ):
                    args = (path, paper_id, "test-binding", view.project.id)
                    task = asyncio.create_task(
                        paper_scores.score_paper(*args, origin="automatic", on_phase=phase)
                    )
                    try:
                        await asyncio.wait_for(entered.wait(), timeout=2)
                        async with asyncio.timeout(2):
                            while expected not in phases:
                                await asyncio.sleep(0.005)
                        assert not task.done()
                        assert "Receiving scoring response" not in phases
                        receipt = paper_scores._read_attempt(path, paper_id)
                        assert receipt is not None and receipt["status"] == "started"
                        release.set()
                        saved = await asyncio.wait_for(task, timeout=2)
                        assert papers.get_paper(path, paper_id)["score"] == saved
                        assert await paper_scores.score_paper(*args, origin="automatic") == saved
                        assert calls == 1
                        receipt = paper_scores._read_attempt(path, paper_id)
                        assert receipt is not None and receipt["status"] == "persisted"
                    finally:
                        if not task.done():
                            task.cancel()
                            await asyncio.gather(task, return_exceptions=True)

            await score_version("1" * 32, True)
            await score_version("2" * 32, False)

    asyncio.run(scenario())


def main() -> None:
    from score_packet_experiment import run as run_packet_experiment

    run_packet_experiment()
    test_score_transport_phases_across_paper_versions()
    test_scoring_cancel_retry_and_bounded_waits()
    test_combined_writer_archive_and_reader_score()
    test_retained_scientific_samples_after_budget_trim()
    test_multipage_sampling_and_explicit_gap()
    test_native_reader_disposition_and_transfer()
    test_reader_locators_late_intent_and_budget()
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
