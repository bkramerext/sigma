# ruff: noqa: F401
# pyright: reportUndefinedVariable=false
"""Bounded paper evidence validation, rendering safety and durable version scenarios."""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import shutil
import threading
import unicodedata
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any, cast
from unittest.mock import patch

import httpx
import pypdfium2
from editorial_fixture import EditorialFixture

from sigma import papers
from sigma.api import app
from sigma.plan_stream import completed, failure
from sigma.projects import ProjectError, initialize_project, inspect_project, read_project_artifact


def mock_pdf_inspection():
    """Fixture control-flow tests use sentinel PDF bytes, not validated PDFs."""
    return patch.object(papers, "_pdf_text_bounds_diagnostics", return_value=(1, []))


def draft(ref: str = "project:pid") -> papers.PaperDraft:
    return papers.PaperDraft.model_validate(
        {
            "title": "An evidence-bound exploratory note",
            "abstract": "This paper describes an exploratory record and its limitations. No formal result is asserted beyond the saved evidence.",
            "abstract_claim_ids": ["C1"],
            "problem_framing": ["The question is bounded by the saved project objective."],
            "problem_framing_claim_ids": ["C1"],
            "methods": ["We reviewed the saved sessions and their durable artifacts."],
            "methods_claim_ids": ["C1"],
            "claims": [
                {
                    "id": "C1",
                    "statement": "The saved project contains a research objective.",
                    "status": "established",
                    "evidence_refs": [ref],
                    "reasoning": "The objective is explicitly present in the project snapshot.",
                }
            ],
            "sections": [
                {
                    "heading": "Evidence reviewed",
                    "paragraphs": ["The complete snapshot was retained."],
                    "claim_ids": ["C1"],
                },
                {
                    "heading": "Interpretation",
                    "paragraphs": [r"The formula is $R(n)=1+\frac{n(n+1)}{2}$."],
                    "claim_ids": ["C1"],
                },
            ],
            "limitations": ["This paper does not establish a formal proof."],
            "open_obligations": ["A human should review the argument."],
            "conclusions": ["Only claims tied to the recorded snapshot are presented."],
            "conclusion_claim_ids": ["C1"],
            "validation_warnings": ["No external references were supplied."],
        }
    )


def fast_package(section_count: int = 2) -> tuple[dict[str, Any], papers.FastLongPaperPlan]:
    project_ref = "project:fast-fixture"
    session_ref = "session:onp-fixture"
    package = {
        "schema": "sigma-paper-evidence-v2",
        "project_id": "fast-fixture",
        "sources": [
            {
                "id": project_ref,
                "kind": "project",
                "data": {
                    "title": "A saved mathematical investigation",
                    "problem": "Assess the recorded candidate proof and its assumptions.",
                    "investigation_type": "mathematical",
                    "difficulty": "hard",
                },
            },
            {
                "id": session_ref,
                "kind": "session",
                "data": {
                    "reasoning_steps": [
                        "For n=0 the empty arrangement has one region. At step k, the new line has at most k-1 distinct crossings, hence at most k pieces.",
                        "The family L_j:y=jx+j^2 has pairwise distinct intersections along L_k, giving k pieces at every insertion.",
                    ],
                    "skeptic_objections": [
                        "The source argues that separated pieces lie in different old cells; this bridge still needs a formal check."
                    ],
                    "negative_findings": [
                        "No independent proof checker was run.",
                        "No effect.",
                    ],
                    "contradictory_findings": [
                        "The investigator calls the argument complete, while the skeptic records an unresolved convexity obligation."
                    ],
                    "proof_obligations": [
                        "Prove every arrangement cell is convex and every crossed cell splits into two cells."
                    ],
                    "results": {"computed_base_case_n0": 1},
                },
            },
        ],
    }
    plan = papers.FastLongPaperPlan(
        title="A Saved Candidate Argument and Its Verification Gaps",
        abstract=(
            "This paper reconstructs a mathematical candidate from saved evidence, "
            "including its base case, per-step bound, proposed construction, and "
            "unresolved verification obligations. It does not claim formal proof."
        ),
        abstract_claim_ids=["C1"],
        problem_framing=[
            "The project asks for an evidence-bound assessment of the saved argument."
        ],
        problem_framing_claim_ids=["C1"],
        methods=["We inspect the preserved mathematical reasoning and skeptical records."],
        methods_claim_ids=["C1"],
        claims=[
            papers.PaperClaim(
                id="C1",
                statement="The frozen record contains an unverified candidate argument.",
                status="unresolved",
                evidence_refs=[project_ref, session_ref],
                reasoning="The cited project and session records identify the claim and its open checks.",
            )
        ],
        sections=[
            papers.LongSectionPlan(
                heading=f"Evidence stage {index}",
                purpose="Explain the source-linked argument and the supporting or limiting evidence.",
                evidence_refs=[project_ref, session_ref],
                claim_ids=["C1"],
            )
            for index in range(1, section_count + 1)
        ],
        limitations=["The saved argument has not been independently verified."],
        open_obligations=[
            "Prove every arrangement cell is convex and every crossed cell splits into two cells."
        ],
        conclusions=["The evidence supports an unverified candidate, not a certified theorem."],
        conclusion_claim_ids=["C1"],
        validation_warnings=["No independent proof checker was run."],
    )
    return package, plan


def test_paper_section_count_tracks_scientific_complexity() -> None:
    """A short theorem need not acquire filler; complex studies keep sections."""
    _, simple = fast_package(section_count=1)
    assert len(simple.sections) == 1
    assert len(papers.LongPaperPlan.model_validate(simple.model_dump()).sections) == 1
    assert (
        papers._paper_response_schema(papers.FastLongPaperPlan)["properties"]["sections"][
            "minItems"
        ]
        == 1
    )
    assert (
        papers._paper_response_schema(papers.PaperDraft)["properties"]["sections"]["minItems"] == 1
    )
    _, deep = fast_package(section_count=4)
    assert len(deep.sections) == 4
    assert len(papers.FastLongPaperPlan.model_validate(deep.model_dump()).sections) == 4


def test_structured_evidence_short_tail_does_not_crash() -> None:
    """Two fragments with a short tail must merge without IndexError.

    Tadpoles exposed an augmented assignment that popped the last fragment
    before indexing [-2]; this case is deterministic and provider-free.
    """
    field = "reasoning_steps"
    fragment_width = papers.FAST_NOTE_TEXT_LENGTH - min(len(field), 55) - 3
    research = "x" * (fragment_width + 5)
    package = {
        "sources": [
            {
                "id": "session:tadpoles-fixture",
                "kind": "session",
                "data": {field: research},
            }
        ]
    }
    notes, omitted = papers._structured_evidence_index(package)
    assert len(notes) == 1
    assert notes[0].evidence_refs == ["session:tadpoles-fixture"]
    assert research in notes[0].statement
    assert omitted == []


def test_paper_evidence_projections_exclude_request_and_acquisition_provenance() -> None:
    """Request receipts and unread metadata cannot masquerade as domain findings."""
    substantive = "On 14 May the public statement supported option A subject to consent."
    adverse = "The same statement did not authorize option B without further agreement."
    audit = "The historical artifact-access operation returned a record successfully."
    search = "A newly discovered title is not evidence that its contents were read."
    package = {
        "sources": [
            {
                "id": "session:comparison",
                "kind": "session",
                "data": {
                    "findings": [substantive],
                    "negative_findings": [adverse],
                    "results": {
                        "comparison": "The comparison remains subject to further agreement.",
                        "provider_input_audit": {"results": [audit]},
                        "nested": [{"context_retrieval_results": [{"result": audit}]}],
                    },
                    "steps": [
                        {
                            "provider_input_audit": {
                                "kind": "exact_provider_request_body",
                                "request_body": {
                                    "input": [{"role": "user", "content": audit}],
                                    "results": [audit],
                                },
                            },
                            "output": {
                                "context_retrieval_results": [{"result": audit}],
                                "context_requests": [{"target": search}],
                                "reasoning_steps": [{"argument": substantive}],
                            },
                        }
                    ],
                    "optional_external_evidence": [{"excerpt": audit}],
                    "literature_search_attempts": [{"results": [search]}],
                    "literature_search_requests": [{"target": search}],
                },
            }
        ]
    }
    original = papers._json(package)
    notes, omitted = papers._structured_evidence_index(package)
    indexed = "\n".join(note.statement for note in notes)
    assert substantive in indexed and adverse in indexed
    assert audit not in indexed and search not in indexed
    assert not omitted
    assert all(note.evidence_refs == ["session:comparison"] for note in notes)
    records = papers._research_integrity_records(package)
    excerpts = papers._section_original_excerpts(
        records, {"session:comparison"}, "option consent agreement historical artifact", 20_000
    )
    delivered = "\n".join(row["content_excerpt"] for row in excerpts)
    assert substantive in delivered and adverse in delivered
    assert audit not in delivered and search not in delivered
    assert any(
        row["field"] == "results/comparison"
        and row["content"] == "The comparison remains subject to further agreement."
        for row in records
    )
    assert papers._json(package) == original
    # The reader boundary projection needs every distinct original locator,
    # including identical prose at different historical paths.
    all_records = papers._research_integrity_records(package, deduplicate=False)
    assert any(row["field"] == "findings" for row in all_records)
    assert any(row["field"] == "steps/0/output/reasoning_steps" for row in all_records)
    assert audit not in "\n".join(str(row["content"]) for row in all_records)


def test_canonical_document_index_reaches_fallback_section_inputs() -> None:
    package, _ = fast_package()
    package["editorial_guide"] = papers.editorial_guide.frozen_snapshot()
    assert package["editorial_guide"]["version"] == "1.3"
    project = package["sources"][0]["data"]
    project.update(
        {
            "title": "Comparison of coastal access and coordination",
            "problem": "Compare option A and option B using shared coastal access and coordination criteria.",
        }
    )
    alternative_a = "Option A preserves coastal access under the stated weather assumptions."
    alternative_b = "Option B improves emergency coordination but delays coastal access."
    adverse = "Option A cannot guarantee coastal access during severe weather."
    package["sources"][1]["data"] = {
        "results": {"option_a": alternative_a, "option_b": alternative_b},
        "negative_findings": [adverse],
        "context_retrieval_results": {
            "finding": "Option A and option B coastal access coordination records were retrieved."
        },
    }
    texts = [
        "On 14 May the public statement supported option A subject to consent.",
        "On 15 May the comparative study reported a lower delay under option B.",
        "On 16 May the advisory stated that option B requires further agreement.",
    ]

    def saved_row(text: str) -> dict[str, Any]:
        digest = hashlib.sha256(text.encode()).hexdigest()
        return {
            "status": "retrieved",
            "excerpt": text,
            "content_sha256": digest,
            "excerpt_sha256": digest,
        }

    scoped = {
        "id": "uploaded-pdf:decision",
        "kind": "uploaded_pdf",
        "data": saved_row(texts[0]),
        "source_material_scope": {
            "disposition": "historical_only",
            "descriptor": {"title": "Decision statement"},
        },
    }
    optional = []
    for kind, text in zip(("external_scholarly_source", "external_source"), texts[1:], strict=True):
        url = f"https://example.org/{kind}"
        data = {
            **saved_row(text),
            "url": url,
            "id": "external:" + hashlib.sha256(url.encode()).hexdigest(),
        }
        ref = papers.paper_source_citations.saved_optional_ref(data)
        assert ref is not None
        source = {"id": ref, "kind": kind, "data": data}
        if kind == "external_scholarly_source":
            source["scholarly_reference"] = {
                "authors": ["Fixture Author"],
                "title": "Comparative study of conditional response options",
                "year": "2026",
                "venue": "Fixture Journal",
                "volume": "",
                "issue": "",
                "first_page": "",
                "last_page": "",
                "locator": url,
                "metadata_origin": "inspected_html_citation_tags",
            }
        optional.append(source)
    valid = [scoped, *optional]
    denied = [
        {
            **scoped,
            "id": "uploaded-pdf:unread",
            "source_material_scope": {"disposition": "current_unread"},
        },
        {
            **scoped,
            "id": "uploaded-pdf:tampered",
            "data": {**scoped["data"], "excerpt": "An invented unconditional claim."},
        },
        {**optional[0], "id": "wrong-version"},
        {
            **optional[1],
            "id": "retracted",
            "data": {**optional[1]["data"], "retracted": True},
        },
    ]
    package["sources"].extend([*valid, *denied])
    exact_refs = {source["id"] for source in valid}
    denied_refs = {source["id"] for source in denied}
    assert optional[0]["id"] in papers.scholarly_references.catalog(package)
    locators = [
        "historical_only/excerpt",
        "optional_external_evidence/excerpt",
        "optional_external_evidence/excerpt",
    ]
    for source, text, locator in zip(valid, texts, locators, strict=True):
        assert papers._indexed_document_fields(source) == [(locator, text)]
    assert all(not papers._indexed_document_fields(source) for source in denied)

    notes, omissions = papers._structured_evidence_index(package)
    assert not omissions
    for source, text, locator in zip(valid, texts, locators, strict=True):
        assert any(
            note.evidence_refs == [source["id"]] and note.statement == f"{locator}: {text}"
            for note in notes
        )
    assert {row["source_ref"] for row in papers.paper_passages.supplied_records(package)} == {
        scoped["id"]
    }
    assert not any(set(note.evidence_refs) & denied_refs for note in notes)
    project = package["sources"][0]["data"]
    source_ids = {source["id"] for source in package["sources"]}
    fallback = papers._evidence_based_long_plan(
        project,
        notes,
        source_ids,
        package["sources"],
        editorial_layout=True,
        whole_statement_summaries=True,
    )
    assert all(text in fallback.abstract for text in (alternative_a, alternative_b, adverse))
    assert exact_refs <= {ref for section in fallback.sections for ref in section.evidence_refs}
    assert not any(set(section.evidence_refs) & denied_refs for section in fallback.sections)
    state = papers._new_work("a" * 64, "fast-fixture", "b" * 64, "fixture-model", "high")
    state.update(
        {
            "planning_fallback_pending": True,
            "evidence_strategy": "structured_v1",
            "evidence_indexed": True,
            "evidence_notes": [
                papers.EvidenceNote(
                    statement=f"excerpt: {texts[0]}",
                    kind="result",
                    evidence_refs=[scoped["id"]],
                ).model_dump(),
                papers.EvidenceNote(
                    statement="descriptor/title: An unread source is not a verified result.",
                    kind="result",
                    evidence_refs=[denied[0]["id"]],
                ).model_dump(),
            ],
            "provider_calls": 1,
            "provider_calls_total": 1,
            "progress": {"stage": "snapshot", "status": "running"},
        }
    )
    delivered: set[str] = set()
    preview, _ = papers._fast_planner_preview(notes)
    assert any(
        row["evidence_refs"] == [scoped["id"]]
        and row["statement"].startswith("historical_only/excerpt: ")
        for row in preview
    )

    async def provider(input_value, _binding, _config, *, schema_name, **_kwargs):
        assert schema_name == "sigma_long_paper_section"
        assert not any(
            set(row["evidence_refs"]) & denied_refs for row in input_value["evidence_notes"]
        )
        assert "records were retrieved" not in str(input_value["evidence_notes"])
        if scoped["id"] in input_value["section_plan"]["evidence_refs"]:
            assert any(
                row["evidence_refs"] == [scoped["id"]]
                and row["statement"].startswith("historical_only/excerpt: ")
                for row in input_value["evidence_notes"]
            )
            assert any(
                scoped["id"] in claim["evidence_refs"]
                and "historical_only/excerpt" in claim["reasoning"]
                for claim in input_value["shared_claim_register"]
            )
        for row in input_value["original_research_excerpts"]:
            ref = row["source_ref"]
            assert ref not in denied_refs
            if ref in exact_refs:
                source = next(source for source in valid if source["id"] == ref)
                assert row["content_excerpt"] == source["data"]["excerpt"]
                if ref == scoped["id"]:
                    assert row["source_material_disposition"] == "historical_only"
                else:
                    assert row["source_origin"] == "optional_external_evidence"
                delivered.add(ref)
        return papers.LongSectionDraft(
            paragraphs=["The saved evidence remains qualified by its original source scope."]
        ), "fixture-model"

    async def check() -> None:
        with patch.object(papers, "_provider_structured", new=provider):
            output, calls, _ = await papers._generate_long_draft(
                package,
                {"identity": "fixture", "mode": "chatgpt", "token": "fixture"},
                {"model": "fixture-model", "reasoning_effort": "high"},
                state,
                lambda _value: None,
                structured_fast_path=True,
            )
        assert calls == 1 + len(output.sections)
        assert all(text in output.abstract for text in (alternative_a, alternative_b, adverse))
        assert all(
            text in " ".join(output.conclusions) for text in (alternative_a, alternative_b, adverse)
        )

    asyncio.run(check())
    assert delivered == exact_refs


def test_readable_paper_download_names_keep_stable_versions_and_server_headers() -> None:
    """Saved names stay readable and attached to each paper version after edits/deletion."""
    from concurrent.futures import ThreadPoolExecutor

    from sigma import api, project_bundle

    def save_fixture(path: Path, project_id: str, paper_id: str, created_at: str) -> None:
        record = {
            "schema_version": 1,
            "paper_id": paper_id,
            "project_id": project_id,
            "created_at": created_at,
            "snapshot_sha256": "a" * 64,
            "draft": {"title": "A saved paper"},
            "generation": {},
            "validation_warnings": [],
            "tex_source": r"\documentclass{article}\begin{document}Fixture\end{document}",
        }
        papers._save(str(path), record, b"%PDF-fixture")

    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        path = root / "readable-paper.sigma"
        view = initialize_project(path, "  Étoile / Math: Sums!  ", "Count a saved example.")
        first_id, second_id = "a" * 32, "b" * 32
        save_fixture(path, view.project.id, first_id, "2026-10-01T00:00:00+00:00")
        save_fixture(path, view.project.id, second_id, "2026-10-02T00:00:00+00:00")
        papers_found = papers.list_papers(str(path))
        assert [(item["paper_version"], item["download_basename"]) for item in papers_found] == [
            (2, "étoile-math-sums-v2"),
            (1, "étoile-math-sums-v1"),
        ]
        assert papers.paper_download_basename(str(path), first_id) == "étoile-math-sums-v1"
        for endpoint, extension in (
            (api.paper_pdf_view, "pdf"),
            (api.paper_txt_view, "txt"),
            (api.paper_tex_view, "tex"),
        ):
            response = endpoint(first_id, str(path))
            disposition = response.headers["content-disposition"]
            assert f"filename*=UTF-8''%C3%A9toile-math-sums-v1.{extension}" in disposition
            assert first_id not in disposition
        inline = api.paper_pdf_view(first_id, str(path), open_in_browser=True)
        assert inline.headers["content-disposition"].startswith("inline;")
        assert (
            "filename*=UTF-8''%C3%A9toile-math-sums-v1.pdf" in inline.headers["content-disposition"]
        )

        papers.delete_paper(str(path), second_id)
        assert papers.paper_download_basename(str(path), first_id) == "étoile-math-sums-v1"
        third_id = "c" * 32
        save_fixture(path, view.project.id, third_id, "2026-10-03T00:00:00+00:00")
        assert papers.paper_download_basename(str(path), third_id) == "étoile-math-sums-v3"

        # Exercise the portable JSON-project format separately from the legacy
        # directory format; its sequence must travel inside the project bundle.
        source_document = (path / "project.json").read_bytes()
        json_source = root / "editable.json"
        project_bundle.import_bundle(
            project_bundle.portable_bundle({"project.json": source_document}), json_source
        )
        json_id = "d" * 32
        save_fixture(json_source, view.project.id, json_id, "2026-10-04T00:00:00+00:00")
        json_export = json.loads(project_bundle.download_bytes(str(json_source)))
        imported_path = root / "round-trip.json"
        project_bundle.import_bundle(json_export, imported_path)
        fifth_id = "e" * 32
        save_fixture(imported_path, view.project.id, fifth_id, "2026-10-05T00:00:00+00:00")
        assert papers.paper_download_basename(str(imported_path), json_id) == "étoile-math-sums-v1"
        assert papers.paper_download_basename(str(imported_path), fifth_id) == "étoile-math-sums-v2"
        assert papers._paper_filename_slug("/// !!!") == "sigma-paper"
        assert not any(
            paper_id in papers.paper_download_basename(str(path), paper_id)
            for paper_id in (first_id, third_id)
        )

        concurrent_path = root / "concurrent-paper.sigma"
        concurrent_view = initialize_project(
            concurrent_path, "Concurrent Paper", "Allocate distinct stable versions."
        )
        concurrent_ids = [f"{index:032x}" for index in range(1, 13)]
        with ThreadPoolExecutor(max_workers=12) as executor:
            list(
                executor.map(
                    lambda item: save_fixture(
                        concurrent_path,
                        concurrent_view.project.id,
                        item,
                        "2026-10-01T00:00:00+00:00",
                    ),
                    concurrent_ids,
                )
            )
        assert sorted(
            item["paper_version"] for item in papers.list_papers(str(concurrent_path))
        ) == list(range(1, len(concurrent_ids) + 1))


def test_unexpected_paper_exception_yields_sanitized_sse_error() -> None:
    """An unexpected crash must not terminate HTTP 200 without an SSE error."""

    async def check() -> None:
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "paper-error.sigma"
            view = initialize_project(
                path, "Paper error test", "Verify SSE error recovery", research_mode="mathematical"
            )

            async def crash(*_args, **_kwargs):
                raise IndexError("secret saved research must not be exposed")

            with patch.object(papers, "generate", new=crash):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client:
                    response = await client.post(
                        "/api/projects/papers",
                        json={
                            "path": str(path),
                            "expected_project_id": view.project.id,
                            "expected_binding": "chatgpt:fixture",
                            "expected_snapshot_sha256": "a" * 64,
                        },
                    )
            assert response.status_code == 200
            assert '"type": "error"' in response.text
            assert "unexpected paper-generation error" in response.text
            assert "secret saved research" not in response.text

    asyncio.run(check())


def test_paper_sse_accepts_standard_line_endings_across_byte_chunks() -> None:
    """CR, CRLF and LF SSE frames must all preserve a terminal completion."""
    events = [
        {"type": "response.created", "sequence_number": 0, "response": {"id": "paper-cr"}},
        {"type": "response.output_text.delta", "sequence_number": 1, "delta": "café"},
        {
            "type": "response.completed",
            "sequence_number": 2,
            "response": {"id": "paper-cr", "status": "completed", "output": []},
        },
    ]

    class BytewiseStream:
        def __init__(self, content: bytes) -> None:
            self.headers = {"content-type": "text/event-stream"}
            self.content = content

        async def aiter_bytes(self):
            for value in self.content:
                yield bytes((value,))

    observed_output: list[str] = []

    async def saw_output() -> None:
        observed_output.append("delta")

    for line_break in ("\n", "\r\n", "\r"):
        for last_separator in (True, False):
            separator = line_break * 2
            frames = ["data: " + json.dumps(event, ensure_ascii=False) for event in events]
            stream_text = "\ufeff" + separator.join(frames)
            if last_separator:
                stream_text += separator
            content = stream_text.encode("utf-8")
            observed_output.clear()
            result = asyncio.run(
                completed(
                    cast(httpx.Response, BytewiseStream(content)),
                    max_stream_bytes=None,
                    max_event_chars=4_000_000,
                    max_text_bytes=papers.MAX_RESPONSE_BYTES,
                    on_output_delta=saw_output,
                )
            )
            assert observed_output == ["delta"]
            assert result["status"] == "completed"
            assert result["output"][0]["content"][0]["text"] == "café"


def test_long_paper_json_whitespace_guard_respects_strings_and_chunks() -> None:
    """Legitimate whitespace in strings is never treated as JSON formatting."""
    from sigma.paper_stream_guard import JSONWhitespaceGuard, JSONWhitespaceStall

    safe = JSONWhitespaceGuard(limit=64)
    for delta in (
        '{"paragraphs":["This is a prose value ',
        " " * 5000,
        ' still inside string"],"tables":[],"examples":[]}',
    ):
        safe.observe(delta)
    assert not safe.in_string and safe.consecutive == 0

    runaway = JSONWhitespaceGuard(limit=64)
    runaway.observe('{"paragraphs":["Finished prose."],"tables":[]')
    try:
        for _ in range(100):
            runaway.observe(" \n")
    except JSONWhitespaceStall:
        assert runaway.consecutive == 65
    else:
        raise AssertionError("A whitespace-output stall was not detected")


def test_long_paper_section_provider_stops_runaway_without_paid_replay() -> None:
    """A 2,049-character whitespace suffix is not a completed paper section."""
    from sigma.paper_stream_guard import JSONWhitespaceStall

    events = [
        {"type": "response.created", "sequence_number": 0, "response": {"id": "paper-loop"}},
        {
            "type": "response.output_text.delta",
            "sequence_number": 1,
            "delta": '{"paragraphs":["A complete, evidence-linked paragraph."],"tables":[]',
        },
        *[
            {"type": "response.output_text.delta", "sequence_number": n, "delta": " \n" * 80}
            for n in range(2, 25)
        ],
    ]
    dispatched: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        dispatched.append(json.loads(request.content))
        stream = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=stream.encode()
        )

    actual_client = httpx.AsyncClient
    with patch(
        "sigma.papers.httpx.AsyncClient",
        side_effect=lambda **kw: actual_client(transport=httpx.MockTransport(handler), **kw),
    ):
        try:
            asyncio.run(
                papers._provider_structured(
                    {"section_number": 2},
                    {"mode": "chatgpt", "token": "fixture"},
                    {"model": "gpt-6.1-sol", "reasoning_effort": "medium"},
                    instructions="Write this paper section.",
                    schema_name="sigma_long_paper_section",
                    response_model=papers.LongSectionDraft,
                )
            )
        except JSONWhitespaceStall as exc:
            assert "No automatic paid retry" in str(exc)
        else:
            raise AssertionError("Runaway section incorrectly accepted as complete")

    assert len(dispatched) == 1
    assert "max_output_tokens" not in dispatched[0]


def test_long_paper_section_provider_accepts_large_quoted_whitespace() -> None:
    """A substantial quoted paragraph must pass the same guarded SSE path."""
    body = json.dumps(
        {"paragraphs": ["The result is " + " " * 5000 + "supported."], "tables": [], "examples": []}
    )
    events = [
        {"type": "response.created", "sequence_number": 0, "response": {"id": "normal"}},
        {"type": "response.output_text.delta", "sequence_number": 1, "delta": body},
        {
            "type": "response.completed",
            "sequence_number": 2,
            "response": {"id": "normal", "status": "completed", "output": []},
        },
    ]

    async def handler(_request: httpx.Request) -> httpx.Response:
        stream = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=stream.encode()
        )

    actual_client = httpx.AsyncClient
    with patch(
        "sigma.papers.httpx.AsyncClient",
        side_effect=lambda **kw: actual_client(transport=httpx.MockTransport(handler), **kw),
    ):
        parsed, _ = asyncio.run(
            papers._provider_structured(
                {"section_number": 2},
                {"mode": "chatgpt", "token": "fixture"},
                {"model": "gpt-6.1-sol", "reasoning_effort": "medium"},
                instructions="Write this paper section.",
                schema_name="sigma_long_paper_section",
                response_model=papers.LongSectionDraft,
            )
        )
    assert isinstance(parsed, papers.LongSectionDraft)
    assert parsed.paragraphs[0].endswith("supported.")


def test_paper_terminal_sse_event_without_final_separator() -> None:
    """A complete EOF terminal is valid; a truncated final JSON is not."""
    created = (
        b'data: {"type":"response.created","sequence_number":0,"response":{"id":"paper-test"}}\n\n'
    )
    delta = (
        b'data: {"type":"response.output_text.delta","sequence_number":1,'
        b'"delta":"finished section"}\n\n'
    )
    terminal = (
        b'data: {"type":"response.completed","sequence_number":2,'
        b'"response":{"id":"paper-test","status":"completed","output":[]}}'
    )

    class EOFStream:
        def __init__(self, tail: bytes) -> None:
            self.headers = {"content-type": "text/event-stream"}
            self.tail = tail

        async def aiter_bytes(self):
            yield created
            yield delta
            yield self.tail

    for tail in (terminal, terminal + b"\n", terminal + b"\r\n"):
        result = asyncio.run(
            completed(
                cast(httpx.Response, EOFStream(tail)),
                max_stream_bytes=None,
                max_event_chars=4_000_000,
                max_text_bytes=papers.MAX_RESPONSE_BYTES,
            )
        )
        assert result["status"] == "completed"
        assert result["output"][0]["content"][0]["text"] == "finished section"

    # A partially delivered terminal must never certify paid work as complete.
    truncated = terminal[:-9]
    try:
        asyncio.run(
            completed(
                cast(httpx.Response, EOFStream(truncated)),
                max_stream_bytes=None,
                incomplete_message="Paper stream ended before a valid response.completed.",
            )
        )
    except ProjectError as exc:
        assert "before a valid response.completed" in str(exc)
        assert "SSE events: 2" in str(exc)
        assert "last event: response.output_text.delta" in str(exc)
        assert "response started: yes" in str(exc)
        assert "finished section" not in str(exc)
    else:
        raise AssertionError("A truncated terminal must not be accepted")


def test_incomplete_chatgpt_paper_stream_is_rejected() -> None:
    events = [
        {"type": "response.created", "sequence_number": 0, "response": {"id": "resp-paper"}},
        {"type": "response.output_text.delta", "sequence_number": 1, "delta": "partial JSON"},
    ]
    stream = "".join("data: " + json.dumps(event) + "\n\n" for event in events)

    async def handler(_request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)

    real_client = httpx.AsyncClient
    with patch(
        "sigma.papers.httpx.AsyncClient",
        side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    ):
        try:
            asyncio.run(
                papers._provider(
                    {"sources": []},
                    {"mode": "chatgpt", "token": "fixture"},
                    {"model": "gpt-6.1-sol", "reasoning_effort": "high"},
                )
            )
        except papers.PaperTransientFailure as exc:
            assert "Temporary paper-provider failure" in str(exc)
            assert isinstance(exc.__cause__, ProjectError)
            assert "before a valid response.completed" in str(exc.__cause__)
            assert "Completed work is preserved" in str(exc.__cause__)
        else:
            raise AssertionError("Partial provider streams must not produce a paper draft")


def test_api_provider_failure_classification_is_safe_and_actionable() -> None:
    cases = [
        (
            {
                "error": {
                    "code": "invalid_json_schema",
                    "param": "text.format.schema",
                    "message": "private project text",
                }
            },
            "structured-output schema",
            "code=invalid_json_schema",
        ),
        (
            {"error": {"code": "model_not_found", "param": "model"}},
            "selected model",
            "model_not_found",
        ),
        ({"error": {"code": "insufficient_quota"}}, "billing or quota", "insufficient_quota"),
        (
            {"error": {"code": "secret-value", "param": "private input"}},
            "cause is not classified",
            None,
        ),
    ]
    for body, expected, safe_detail in cases:
        try:
            failure(400, body, "api_key")
        except ProjectError as exc:
            message = str(exc)
            assert expected in message
            assert "No automatic retry" in message
            assert "private project text" not in message
            assert "private input" not in message
            if safe_detail:
                assert safe_detail in message
            else:
                assert "secret-value" not in message
        else:
            raise AssertionError("Non-success provider responses must fail without retry")


def test_chatgpt_schema_rejection_is_actionable_and_redacted() -> None:
    try:
        failure(
            400,
            {
                "error": {
                    "code": "invalid_json_schema",
                    "param": "text.format.schema",
                    "message": "SECRET research and access token must not leak",
                }
            },
            "chatgpt",
        )
    except ProjectError as exc:
        message = str(exc)
        assert "structured-output schema" in message
        assert "invalid_json_schema" in message
        assert "HTTP 400" in message
        assert "account remains connected" in message
        assert "SECRET" not in message
        assert "access token" not in message
    else:
        raise AssertionError("Strict-schema rejection must be reported")


def test_visual_preference_controls_one_shot_and_long_paper_wire_schemas() -> None:
    from sigma import editorial_guide

    guide = editorial_guide.frozen_snapshot()
    requests: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(
            400,
            json={
                "error": {
                    "type": "invalid_request_error",
                    "code": "invalid_json_schema",
                    "param": "text.format.schema",
                    "message": "private research content must not be surfaced",
                }
            },
        )

    real_client = httpx.AsyncClient
    with patch(
        "sigma.papers.httpx.AsyncClient",
        side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    ):

        async def exercise() -> None:
            calls = [
                papers._provider(
                    {"sources": [], "editorial_guide": guide},
                    {"mode": "api_key", "token": "fixture"},
                    {"model": "gpt-6.1-sol", "reasoning_effort": "high"},
                ),
                papers._provider(
                    {"sources": []},
                    {"mode": "api_key", "token": "fixture"},
                    {"model": "gpt-6.1-sol", "reasoning_effort": "high"},
                    include_diagrams=False,
                ),
                papers._provider_structured(
                    {"fixture": "input"},
                    {"mode": "api_key", "token": "fixture"},
                    {"model": "gpt-6.1-sol", "reasoning_effort": "high"},
                    instructions="fixture instructions",
                    schema_name="fixture_long_paper_stage",
                    response_model=papers.PaperDraft,
                ),
                papers._provider_structured(
                    {"fixture": "input"},
                    {"mode": "api_key", "token": "fixture"},
                    {"model": "gpt-6.1-sol", "reasoning_effort": "high"},
                    instructions="fixture instructions",
                    schema_name="sigma_paper_evidence_batch",
                    response_model=papers.EvidenceBatchResult,
                ),
            ]
            for call in calls:
                try:
                    await call
                except ProjectError as exc:
                    assert "code=invalid_json_schema" in str(exc)
                    assert "param=text.format.schema" in str(exc)
                    assert "private research content" not in str(exc)
                else:
                    raise AssertionError("Mock HTTP 400 must not create a draft")

        asyncio.run(exercise())

        assert len(requests) == 4  # one attempt per path/stage; no retry/fallback
        assert guide["markdown"] in requests[0]["instructions"]
        assert "editorial_guide" not in json.loads(requests[0]["input"])
        assert guide["markdown"] not in requests[1]["instructions"]
        checked_schema = requests[0]["text"]["format"]["schema"]
        assert "diagrams" in checked_schema["properties"]
        assert "tables" in checked_schema["$defs"]["PaperSection"]["properties"]
        assert "VISUALS" in requests[0]["instructions"]
        unchecked_schema = requests[1]["text"]["format"]["schema"]
        assert "diagrams" not in unchecked_schema["properties"]
        assert "tables" not in unchecked_schema["$defs"]["PaperSection"]["properties"]
        assert "PaperDiagram" not in unchecked_schema["$defs"]
        assert "PaperTable" not in unchecked_schema["$defs"]
        assert "VISUALS" not in requests[1]["instructions"]
        assert "TABLES" not in requests[1]["instructions"]
    for request in requests:
        assert request["model"] == "gpt-6.1-sol"
        assert request["reasoning"] == {"effort": "high"}
        assert request["store"] is False
        assert request["max_output_tokens"] == 12000
        assert request["text"]["format"]["type"] == "json_schema"
        assert request["text"]["format"]["strict"] is True
        assert request["text"]["format"]["schema"]
        schema = request["text"]["format"]["schema"]
        assert set(schema["required"]) == set(schema["properties"])
    assert set(requests[-1]["text"]["format"]["schema"]["required"]) == {
        "notes",
        "conflicts_or_gaps",
        "covered_field_refs",
        "omitted_fields",
    }


def test_tex_proofreading_preserves_science_and_checkpoints_provider_work() -> None:
    with TemporaryDirectory() as temporary:
        checkpoint_path = Path(temporary) / "proofreading.sigma"
        initialize_project(
            checkpoint_path,
            "Proofreading fixture",
            "Preserve authored TeX.",
            research_mode="mathematical",
        )
        view = inspect_project(checkpoint_path)
        state = papers._new_work(
            "a" * 64, view.project.id, "b" * 64, "fixture", "high", kind="one_shot"
        )
        tex = (
            r"\documentclass{article}"
            + "\n"
            + r"\begin{document}"
            + "\n"
            + r"$\\alpha=3$"
            + "\n"
            + r"The result holds. \\cite{source:one}"
            + "\n"
            + r"\end{document}"
            + "\n"
        )
        calls = 0
        progress: list[papers.PaperProgressEvent] = []

        async def provider(_input, _binding, _config, *, response_model, **_kwargs):
            nonlocal calls
            calls += 1
            assert response_model is papers.TeXProofreadResult
            if r"\\alpha" not in _input["exact_tex_chunk"]:
                return response_model(corrections=[]), "fixture"
            return (
                response_model(
                    corrections=[
                        papers.TeXCorrection(
                            category="math_notation",
                            find=r"\\alpha",
                            replace=r"\alpha",
                            rationale="Remove an accidental extra escape in math mode.",
                        )
                    ]
                ),
                "fixture",
            )

        async def report(
            stage: papers.PaperProgressStage,
            current: int | None,
            total: int | None,
            state: papers.PaperProgressState = "active",
            *,
            detail: str | None = None,
        ) -> None:
            progress.append(
                {
                    "type": "progress",
                    "state": state,
                    "stage": stage,
                    "current": current,
                    "total": total,
                    "started_at": "2026-10-31T00:00:00+00:00",
                    "elapsed_seconds": 0,
                    "detail": detail,
                }
            )

        async def run() -> tuple[str, dict]:
            with (
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                mock_pdf_inspection(),
                patch.object(papers, "_provider_structured", new=provider),
            ):
                return await papers._proofread_tex(
                    tex,
                    state,
                    binding={"identity": "fixture", "mode": "api_key", "token": "fixture"},
                    config={"model": "fixture", "reasoning_effort": "high"},
                    project_id=view.project.id,
                    project_path_value=str(checkpoint_path),
                    report=report,
                )

        corrected, provenance = asyncio.run(run())
        assert corrected != tex
        assert r"$\alpha=3$" in corrected
        assert r"\\cite{source:one}" in corrected
        assert provenance["status"] == "complete"
        assert provenance["provider_calls_attempted"] == 2
        assert provenance["pass_number"] == 2
        assert provenance["corrections"] == ["math_notation"]
        assert provenance["original_sha256"] == papers.hashlib.sha256(tex.encode()).hexdigest()
        proofread_progress = [item for item in progress if item["stage"] == "proofreading"]
        assert proofread_progress
        assert all(
            item["state"] in {"active", "milestone", "complete", "failed", "cancelled"}
            for item in progress
        )
        assert any(
            item["detail"] and "Pass 1 of up to 3 · Checking typesetting" in item["detail"]
            for item in proofread_progress
        )
        assert any(
            item["detail"]
            and "Applying mechanical corrections" in item["detail"]
            and item["state"] == "milestone"
            for item in proofread_progress
        )
        assert any(
            item["detail"]
            and "Verifying corrected TeX" in item["detail"]
            and item["state"] == "milestone"
            for item in proofread_progress
        )
        assert any(
            item["detail"] and "Pass 2 of up to 3" in item["detail"] for item in proofread_progress
        )
        completed_calls = calls
        resumed, reused = asyncio.run(run())
        assert resumed == corrected
        assert reused["status"] == "complete"
        assert calls == completed_calls, "A completed proofreading call must not be repeated"
        if shutil.which("tectonic"):
            compiled = papers._compile_pdf(corrected, timeout_seconds=90)
            assert compiled.startswith(b"%PDF-")


def test_tex_proofreader_three_passes_with_early_convergence() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "three-pass.sigma"
        view = initialize_project(
            path, "Three-pass fixture", "Convergent corrections.", research_mode="mathematical"
        )
        state = papers._new_work(
            "a" * 64, view.project.id, "b" * 64, "fixture", "high", kind="one_shot"
        )
        tex = (
            r"\documentclass{article}"
            + "\n"
            + r"\begin{document}"
            + "\n"
            + r"$\\alpha+\\beta=3$"
            + "\n"
            + r"\end{document}"
            + "\n"
        )
        calls = 0

        async def provider(_payload, *_args, **_kwargs):
            nonlocal calls
            calls += 1
            _kwargs["usage_sink"]["accepted_attempt"] = {
                "provider": "vertex" if calls % 2 else "openai",
                "model": "fixture",
                "effort": "high",
                "attempt_id": f"proofread-{calls}",
            }
            corrections = []
            if calls <= 2:
                symbol = "alpha" if calls == 1 else "beta"
                corrections = [
                    papers.TeXCorrection(
                        category="math_notation",
                        find=r"\\" + symbol,
                        replace="\\" + symbol,
                        rationale="Correct a double TeX escape.",
                    )
                ]
            return papers.TeXProofreadResult(corrections=corrections), "fixture"

        async def report(*_args, **_kwargs):
            return None

        async def run():
            with (
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                patch.object(papers, "_provider_structured", new=provider),
            ):
                return await papers._proofread_tex(
                    tex,
                    state,
                    binding={"identity": "fixture", "mode": "api_key", "token": "fixture"},
                    config={"model": "fixture", "reasoning_effort": "high"},
                    project_id=view.project.id,
                    project_path_value=str(path),
                    report=report,
                )

        result, checkpoint = asyncio.run(run())
        assert papers.MAX_PROOFREADER_PASSES == 3
        assert checkpoint["pass_number"] == 3
        assert checkpoint["provider_calls_attempted"] == 3
        assert checkpoint["status"] == "complete"
        assert r"$\alpha+\beta=3$" in result
        assert calls == 3
        durable = papers._load_work(str(path))
        assert durable is not None
        receipts = durable["proofreading_completed_attempts"]
        assert set(receipts) == {"1", "2", "3"}
        assert [receipts[str(i)]["provider"] for i in range(1, 4)] == [
            "vertex",
            "openai",
            "vertex",
        ]
        state.clear()
        state.update(durable)
        again, _ = asyncio.run(run())
        assert again == result
        assert calls == 3
        assert state["proofreading_completed_attempts"] == receipts


def _assert_proofreading_resume_after_revised_pass(legacy_revision: int) -> None:
    """Real generation resume uses the original render identity, not the active pass."""
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "revised-proofreading.sigma"
        view = initialize_project(
            path,
            "Proofreading resume",
            "Keep the authored conclusion.",
            research_mode="mathematical",
        )
        credential = {"identity": "fixture:proofread", "mode": "api_key", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "fixture-model",
            "reasoning_effort": "high",
        }
        identifier = "1234567890abcdef" * 4
        raw_tex = (
            r"\documentclass{article}"
            + "\n"
            + r"\begin{document}"
            + "\n"
            + r"$\\alpha=3$"
            + "\nRecorded request: "
            + identifier
            + "\n"
            + r"\end{document}"
            + "\n"
        )

        def render_fixture(*_args, **kwargs):
            return raw_tex.replace(
                identifier,
                papers._latex_prose(
                    identifier, wrap_identifiers=kwargs["paper_render_revision"] >= 3
                ),
            )

        original_tex = render_fixture(paper_render_revision=legacy_revision)
        author_calls = 0
        received_chunks: list[str] = []

        async def fixture_score(path_value, paper_id, *_args, **_kwargs):
            if legacy_revision < 3:
                # Preserve the existing historical mock/diagnostic coverage.
                return {"total": 76}
            from sigma import paper_scores

            record = papers.get_paper(path_value, paper_id, include_tex=False)
            judgment = paper_scores.PaperJudgment.model_validate(
                {
                    category: {"earned": 80, "explanation": "Fixture scoring."}
                    for category in paper_scores.WEIGHTS
                }
            )
            return paper_scores._save_score(
                path_value, paper_id, paper_scores._make_score(judgment, record["pdf_sha256"])
            )

        events: list[papers.PaperProgressEvent] = []

        async def author(package, *_args):
            nonlocal author_calls
            author_calls += 1
            source = next(item["id"] for item in package["sources"] if item["kind"] == "project")
            return draft(source), config["model"]

        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def provider(payload, *_args, **_kwargs):
            editorial = editorial_fixture.respond(payload, **_kwargs)
            if editorial is not None:
                return editorial
            chunk = payload["exact_tex_chunk"]
            received_chunks.append(chunk)
            corrections = (
                [
                    papers.TeXCorrection(
                        category="math_notation",
                        find=r"\\alpha",
                        replace=r"\alpha",
                        rationale="Repair a double escape.",
                    )
                ]
                if r"\\alpha" in chunk
                else []
            )
            return papers.TeXProofreadResult(corrections=corrections), config["model"]

        async def run(*, interrupt: bool = False):
            async def collect(event: papers.PaperProgressEvent) -> None:
                events.append(event)
                if (
                    interrupt
                    and event["stage"] == "proofreading"
                    and (event["detail"] or "").startswith("Pass 2 of up to 3 · Checking")
                ):
                    raise asyncio.CancelledError()

            return await asyncio.wait_for(
                papers.generate(
                    str(path), credential["identity"], view.project.id, progress=collect
                ),
                timeout=30,
            )

        async def exercise() -> None:
            with (
                patch.object(
                    papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)
                ),
                patch.object(
                    papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
                ),
                patch.object(papers, "_provider", new=author),
                patch.object(papers, "_provider_structured", new=provider),
                patch.object(papers, "_tex", new=render_fixture),
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                patch.object(
                    papers.paper_writing_sources,
                    "select",
                    new=lambda *_args, **_kwargs: asyncio.sleep(0, result=([], "unavailable")),
                ),
                patch("sigma.paper_scores.score_paper", new=fixture_score),
                mock_pdf_inspection(),
            ):
                try:
                    with patch.object(
                        papers, "_paper_render_revision", return_value=legacy_revision
                    ):
                        await run(interrupt=True)
                except asyncio.CancelledError:
                    pass
                else:
                    raise AssertionError("The second-pass interruption must reach generation")
                saved = papers._load_work(str(path))
                assert saved is not None
                checkpoint = saved["proofreading"]
                assert checkpoint["pass_number"] == 2
                assert checkpoint["attempts"] == ["pending"]
                assert checkpoint["initial_tex"] != original_tex
                assert checkpoint["provider_calls_attempted"] == 1
                assert papers._proofreading_matches_render(checkpoint, original_tex)
                assert not papers._proofreading_matches_render(
                    checkpoint, original_tex.replace("=3", "=4")
                )
                assert received_chunks == [original_tex]
                assert saved["paper_render_revision"] == legacy_revision
                if legacy_revision == 1:
                    saved.pop("paper_render_revision")
                    papers._save_work(str(path), saved)
                resumed = await run()
                result = papers.get_paper(str(path), resumed["paper_id"])
                assert author_calls == 1
                assert received_chunks == [original_tex, checkpoint["initial_tex"]]
                assert result["generation"]["proofreading"]["provider_calls_attempted"] == 2
                assert result["generation"]["proofreading"]["prior_render_provider_calls"] == 0
                assert r"$\alpha=3$" in result["tex_source"]
                assert papers._load_work(str(path)) is None

                # The next independent version must acquire/release the same project
                # gate normally and must not inherit the previous version's cursor.
                next_version = await run()
                assert next_version["paper_id"] != resumed["paper_id"]
                assert author_calls == 2
                wrapped = papers._latex_prose(identifier)
                assert wrapped != identifier
                assert received_chunks == [
                    original_tex,
                    checkpoint["initial_tex"],
                    raw_tex.replace(identifier, wrapped),
                    raw_tex.replace(identifier, wrapped).replace(r"\\alpha", r"\alpha"),
                ]
                assert papers._load_work(str(path)) is None
                assert any(
                    "Compiling for diagnostics" in (event["detail"] or "") for event in events
                )

        asyncio.run(exercise())


def test_proofreading_resume_after_revised_pass_and_second_paper() -> None:
    for legacy_revision in (1, 2, 3, 4):
        _assert_proofreading_resume_after_revised_pass(legacy_revision)


def test_proofreading_resume_does_not_replay_rejected_chunk() -> None:
    """A pause after a known rejected response must not dispatch it a second time."""
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "rejected-proofreading.sigma"
        view = initialize_project(
            path, "Rejected patch", "Protect the authored conclusion.", research_mode="mathematical"
        )
        state = papers._new_work(
            "a" * 64, view.project.id, "b" * 64, "fixture", "high", kind="one_shot"
        )
        tex = (
            r"\documentclass{article}"
            + "\n"
            + r"\begin{document}"
            + "\n\n"
            + "The result is 3. "
            + "A " * 5_500
            + "\n\n"
            + "B " * 5_500
            + "\n\n"
            + r"\end{document}"
            + "\n"
        )
        assert len(papers._tex_chunks(tex)) == 2
        calls: list[int] = []

        async def provider(payload, *_args, **_kwargs):
            number = payload["chunk_number"]
            calls.append(number)
            corrections = (
                [
                    papers.TeXCorrection(
                        category="spacing",
                        find="result is 3",
                        replace="result is 4",
                        rationale="Unsafe scientific mutation.",
                    )
                ]
                if number == 1
                else []
            )
            return papers.TeXProofreadResult(corrections=corrections), "fixture"

        async def run(*, interrupt: bool = False):
            async def report(stage, current, total, state="active", *, detail=None):
                if interrupt and state == "milestone" and current == 1:
                    raise asyncio.CancelledError()

            with (
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                patch.object(papers, "_provider_structured", new=provider),
            ):
                return await asyncio.wait_for(
                    papers._proofread_tex(
                        tex,
                        state,
                        binding={"identity": "fixture", "mode": "api_key", "token": "fixture"},
                        config={"model": "fixture", "reasoning_effort": "high"},
                        project_id=view.project.id,
                        project_path_value=str(path),
                        report=report,
                    ),
                    timeout=30,
                )

        try:
            asyncio.run(run(interrupt=True))
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("Expected safe-boundary interruption")
        saved = papers._load_work(str(path))
        assert saved is not None
        assert saved["proofreading"]["attempts"] == ["rejected", "pending"]
        assert calls == [1]
        state = saved
        resumed, provenance = asyncio.run(run())
        assert calls == [1, 2]
        assert provenance["provider_calls_attempted"] == 2
        assert provenance["status"] == "fallback"
        assert resumed == tex


def test_tex_diagnostics_allow_geometry_fixes_but_protect_visual_data() -> None:
    normal = r"\documentclass{article}\begin{document}Result $x=3$.\end{document}"
    assert papers._tex_static_diagnostics(normal) == []
    malformed = (
        r"\documentclass{article}\begin{document}\begin{align}x=3\end{equation}"
        r"\\alpha\end{document}"
    )
    warnings = papers._tex_static_diagnostics(malformed)
    assert any("Mismatched TeX environment" in warning for warning in warnings)
    assert any("double-escaped" in warning for warning in warnings)

    table_before = (
        r"\begin{longtable}{p{\dimexpr\linewidth/2\relax}p{\dimexpr\linewidth/2\relax}}"
        r"Campus & 3 GPUs\\\end{longtable}"
    )
    table_after = (
        r"\begin{longtable}{p{\dimexpr\linewidth/3\relax}p{\dimexpr\linewidth*2/3\relax}}"
        r"Campus & 3 GPUs\\\end{longtable}"
    )
    assert papers._tex_semantic_signature(table_before) == papers._tex_semantic_signature(
        table_after
    )
    assert papers._tex_semantic_signature(table_before) != papers._tex_semantic_signature(
        table_after.replace("3 GPUs", "4 GPUs")
    )

    diagram_before = (
        r"\begin{tikzpicture}\node[draw,text width=3cm] (campus) at (0,0) {Campus model};"
        r"\end{tikzpicture}"
    )
    diagram_after = (
        r"\begin{tikzpicture}\node[draw,text width=4cm] (campus) at (2,1) {Campus model};"
        r"\end{tikzpicture}"
    )
    assert papers._tex_semantic_signature(diagram_before) == papers._tex_semantic_signature(
        diagram_after
    )
    assert papers._tex_semantic_signature(diagram_before) != papers._tex_semantic_signature(
        diagram_after.replace("Campus model", "Frontier model")
    )
    assert papers._tex_semantic_signature("$α=3$") == papers._tex_semantic_signature(r"$\alpha=3$")


def test_tex_proofreader_rejects_scientific_edits_and_does_not_replay_uncertain_calls() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "proofreading-recovery.sigma"
        view = initialize_project(
            path,
            "Proofreading recovery",
            "Preserve an authored conclusion.",
            research_mode="mathematical",
        )
        state = papers._new_work(
            "c" * 64, view.project.id, "d" * 64, "fixture", "high", kind="one_shot"
        )
        tex = "\\documentclass{article}\n\\begin{document}\nThe result is 3.\n\\end{document}\n"
        calls = 0

        async def mutate(_input, _binding, _config, *, response_model, **_kwargs):
            nonlocal calls
            calls += 1
            return (
                response_model(
                    corrections=[
                        papers.TeXCorrection(
                            category="spacing",
                            find="result is 3",
                            replace="result is 4",
                            rationale="Fixture malicious scientific edit.",
                        )
                    ]
                ),
                "fixture",
            )

        async def report(*_args, **_kwargs):
            return None

        async def run() -> tuple[str, dict]:
            with (
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                mock_pdf_inspection(),
                patch.object(papers, "_provider_structured", new=mutate),
            ):
                return await papers._proofread_tex(
                    tex,
                    state,
                    binding={"identity": "fixture", "mode": "api_key", "token": "fixture"},
                    config={"model": "fixture", "reasoning_effort": "high"},
                    project_id=view.project.id,
                    project_path_value=str(path),
                    report=report,
                )

        preserved, provenance = asyncio.run(run())
        assert preserved == tex
        assert provenance["status"] == "fallback"
        assert provenance["corrections"] == []
        assert "changed protected scientific" in provenance["fallback_reason"]
        assert calls == 1

        interrupted_state = papers._new_work(
            "e" * 64, view.project.id, "f" * 64, "fixture", "high", kind="one_shot"
        )
        large_tex = (
            "\\documentclass{article}\n\\begin{document}\n\n"
            + "A " * 5_500
            + "\n\n"
            + "B " * 5_500
            + "\n\n\\end{document}\n"
        )
        assert len(papers._tex_chunks(large_tex)) == 2
        resumed_calls = 0

        async def interrupt_second(_input, _binding, _config, *, response_model, **_kwargs):
            nonlocal resumed_calls
            resumed_calls += 1
            if resumed_calls == 2:
                raise asyncio.CancelledError()
            return response_model(corrections=[]), "fixture"

        async def interrupt() -> None:
            with (
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                mock_pdf_inspection(),
                patch.object(papers, "_provider_structured", new=interrupt_second),
            ):
                await papers._proofread_tex(
                    large_tex,
                    interrupted_state,
                    binding={"identity": "fixture", "mode": "api_key", "token": "fixture"},
                    config={"model": "fixture", "reasoning_effort": "high"},
                    project_id=view.project.id,
                    project_path_value=str(path),
                    report=report,
                )

        try:
            asyncio.run(interrupt())
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("The proofreader fixture should interrupt on its second chunk")
        assert interrupted_state["proofreading"]["attempts"] == ["complete", "dispatched"]
        with patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"):
            recovered, recovered_provenance = asyncio.run(
                papers._proofread_tex(
                    large_tex,
                    interrupted_state,
                    binding={"identity": "fixture", "mode": "api_key", "token": "fixture"},
                    config={"model": "fixture", "reasoning_effort": "high"},
                    project_id=view.project.id,
                    project_path_value=str(path),
                    report=report,
                )
            )
        assert recovered == large_tex
        assert recovered_provenance["status"] == "fallback"
        assert resumed_calls == 2, "The ambiguous second provider call must not be replayed"


def test_one_shot_and_long_form_both_proofread_before_compiling() -> None:
    with TemporaryDirectory() as temporary:
        one_path = Path(temporary) / "one-shot.sigma"
        long_path = Path(temporary) / "long-form.sigma"
        one_view = initialize_project(
            one_path, "One-shot proofreading", "Test stage ordering.", research_mode="mathematical"
        )
        long_view = initialize_project(
            long_path,
            "Long-form proofreading",
            "Test stage ordering.",
            research_mode="mathematical",
        )
        credential = {"identity": "fixture:proofread", "mode": "api_key", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
        }
        events: dict[str, list[papers.PaperProgressEvent]] = {"one": [], "long": []}
        compile_timings: dict[str, list[float]] = {"one": [], "long": []}
        compile_calls: dict[str, int] = {"one": 0, "long": 0}
        proofreader_calls = 0
        real_compile = papers._compile_pdf

        async def author(package, *_args):
            source = next(item["id"] for item in package["sources"] if item["kind"] == "project")
            return draft(source), config["model"]

        async def long_author(package, _binding, _config, state, _save, *_args, **_kwargs):
            source = next(item["id"] for item in package["sources"] if item["kind"] == "project")
            state["provider_calls"] = 2
            state["provider_calls_total"] = 2
            long_draft = draft(source)
            passages = [
                "The frozen premise identifies the scope of this deterministic review. ",
                "The displayed recurrence is interpreted only under the recorded assumptions. ",
                "The boundary case is retained as an explicit check on the stated implication. ",
                "No additional empirical observation or theorem is inferred from this fixture. ",
            ]
            sections = [
                papers.PaperSection(
                    heading=f"Long-form evidence analysis {section_number}",
                    paragraphs=[
                        f"Case {section_number}.{paragraph_number}: "
                        + passages[(section_number + paragraph_number) % len(passages)] * 6
                        for paragraph_number in range(8)
                    ],
                    claim_ids=["C1"],
                )
                for section_number in range(1, 5)
            ]
            table = papers.PaperTable(
                caption="Long-form fixture assumptions and validation outcomes.",
                headers=["Case", "Assumption", "Outcome"],
                rows=[
                    ["Initial", "Saved value fixed", "Checked"],
                    ["Step", "Recurrence applies", "Conditional"],
                    ["Extension", "No new premise", "Unresolved"],
                ],
                evidence_refs=[source],
                claim_ids=["C1"],
            )
            sections[0] = sections[0].model_copy(update={"tables": [table]})
            long_diagram = papers.PaperDiagram(
                caption="The bounded long-form analysis workflow.",
                nodes=[
                    papers.DiagramNode(id="source", label="Frozen evidence"),
                    papers.DiagramNode(id="analysis", label="Analyze assumptions"),
                    papers.DiagramNode(id="checks", label="Check boundary cases"),
                    papers.DiagramNode(id="limits", label="Record limitations"),
                ],
                edges=[
                    papers.DiagramEdge(source="source", target="analysis"),
                    papers.DiagramEdge(source="analysis", target="checks"),
                    papers.DiagramEdge(source="checks", target="limits"),
                ],
                evidence_refs=[source],
                claim_ids=["C1"],
            )
            return (
                long_draft.model_copy(update={"sections": sections, "diagrams": [long_diagram]}),
                2,
                0,
            )

        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def proofreader(_input, _binding, _config, *, response_model, **_kwargs):
            nonlocal proofreader_calls
            editorial = editorial_fixture.respond(_input, response_model=response_model, **_kwargs)
            if editorial is not None:
                return editorial
            proofreader_calls += 1
            assert response_model is papers.TeXProofreadResult
            return response_model(corrections=[]), config["model"]

        async def run(path: Path, view, key: str, force_long: bool = False):
            async def collect(event: papers.PaperProgressEvent) -> None:
                events[key].append(event)

            def measured_compile(tex: str, **kwargs) -> bytes:
                compile_calls[key] += 1
                compile_number = compile_calls[key]
                if not shutil.which("tectonic"):
                    has_layout_warning = (key == "one" and compile_number in {2, 3, 4}) or (
                        key == "long" and compile_number == 2
                    )
                    if has_layout_warning:
                        kwargs["diagnostics"].append("Overfull \\hbox (10.0pt too wide)")
                    return b"%PDF-fixture"
                started = perf_counter()
                result = real_compile(tex, **kwargs)
                compile_timings[key].append(perf_counter() - started)
                has_layout_warning = (key == "one" and compile_number in {2, 3, 4}) or (
                    key == "long" and compile_number == 2
                )
                if has_layout_warning:
                    kwargs["diagnostics"].append("Overfull \\hbox (10.0pt too wide)")
                return result

            with (
                patch.object(
                    papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)
                ),
                patch.object(
                    papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
                ),
                patch.object(papers, "_provider", new=author),
                patch.object(papers, "_generate_long_draft", new=long_author),
                patch.object(papers, "_provider_structured", new=proofreader),
                patch(
                    "sigma.paper_scores.score_paper",
                    new=lambda *_args, **_kwargs: asyncio.sleep(0, result={"total": 76}),
                ),
                # This test exercises TeX stage ordering, not external
                # publication compilation. Keep the optional source set empty.
                patch.object(
                    papers.paper_writing_sources,
                    "select",
                    new=lambda *_args, **_kwargs: asyncio.sleep(0, result=([], "unavailable")),
                ),
                patch.object(papers, "_compile_pdf", new=measured_compile),
                mock_pdf_inspection(),
            ):
                return await papers.generate(
                    str(path),
                    credential["identity"],
                    view.project.id,
                    progress=collect,
                    force_long_form=force_long,
                )

        one = asyncio.run(run(one_path, one_view, "one"))
        long = asyncio.run(run(long_path, long_view, "long", force_long=True))
        expected_proofreader_calls = 0
        for key, result in (("one", one), ("long", long)):
            stages = [
                event["stage"]
                for event in events[key]
                if event["state"] in {"active", "milestone", "complete"}
            ]
            assert (
                stages.index("validation") < stages.index("proofreading") < stages.index("compile")
            )
            assert (
                stages.index("compile")
                < stages.index("pdf_check")
                < stages.index("scoring")
                < stages.index("complete")
            )
            check_events = [event for event in events[key] if event["stage"] == "pdf_check"]
            assert len(check_events) >= 1, events[key]
            assert check_events[0]["detail"] == (
                "Checking PDF pass 1 of 3; TeX is authoritative and PDFs are not edited."
            )
            record = papers.get_paper(
                str(one_path if key == "one" else long_path), result["paper_id"]
            )
            assert record["generation"]["proofreading"]["attempted"] is True
            assert record["generation"]["proofreading"]["ai_performed"] is True
            assert (
                1
                <= record["generation"]["proofreading"]["provider_calls_attempted"]
                <= (papers.MAX_PROOFREAD_CALLS)
            )
            expected_proofreader_calls += record["generation"]["proofreading"][
                "provider_calls_attempted"
            ]
            assert (
                record["generation"]["provider_calls_attempted"]
                == record["generation"]["provider_calls_lifetime_total"]
            )
            assert record["generation"]["long_form"] is (key == "long")
            if key == "one":
                assert record["generation"]["pdf_check_final_pass"] == 3
                assert [item["pass"] for item in record["generation"]["pdf_check_passes"]] == [
                    1,
                    2,
                    3,
                ]
                assert len(record["generation"]["layout_repairs"]) == 2
                assert r"\emergencystretch=8em" in record["tex_source"]
                assert record["generation"]["layout_status"] == "needs_review"
                assert record["generation"]["publication_status"] == "needs_review"
                assert any(
                    "within three TeX rendering passes" in warning
                    for warning in record["validation_warnings"]
                )
                assert [
                    event["current"]
                    for event in events[key]
                    if event["stage"] == "pdf_check" and event["state"] == "active"
                ] == [1, 2, 3]
            else:
                assert record["generation"]["pdf_check_final_pass"] == 2
                assert len(record["generation"]["layout_repairs"]) == 1
                assert record["generation"]["layout_status"] == "no_severe_box_warnings_reported"
            pdf = papers.get_pdf(str(one_path if key == "one" else long_path), result["paper_id"])
            assert pdf.startswith(b"%PDF-")
            if key == "long":
                assert not any(
                    "Overfull" in diagnostic
                    for diagnostic in record["generation"]["proofreading"]["unresolved_diagnostics"]
                )
            if shutil.which("tectonic"):
                expected_compiles = 4 if key == "one" else 3
                assert compile_calls[key] == expected_compiles
                print(
                    f"PASS deterministic {key} end-to-end Tectonic path: "
                    f"{len(record['tex_source'].encode())} TeX bytes, {len(pdf)} PDF bytes, "
                    f"{expected_compiles} compiles in {sum(compile_timings[key]):.3f}s, "
                    f"{record['generation']['proofreading']['provider_calls_attempted']} proofreader call(s)"
                )
            else:
                assert compile_timings[key] == []
        assert proofreader_calls == expected_proofreader_calls


def test_opening_summary_wire_does_not_cut_off_complete_sentence() -> None:
    """The old 1600-character field ceiling could force completed JSON with unfinished prose."""
    from pydantic import ValidationError

    # A production-shaped opening followed by a substantive qualification
    # crossing the former wire cap. Keep every character, including the
    # qualifying final clause, through runtime validation and rendering.
    first = (
        "The evidence supports a conditional comparison of distinct policy choices, "
        "not an overall ranking. "
    )
    prefix = first * 15
    tail = (
        "Confidence is strongest in these documentary and logical distinctions and "
        "insufficiently supported for an overall ranking of policy commitments."
    )
    opening = prefix + tail
    assert len(prefix) < 1600 < len(opening) < 8000
    assert not opening[:1600].endswith(".")
    paper = draft()
    payload = paper.model_dump()
    payload["abstract"] = opening
    validated = papers.PaperDraft.model_validate_json(json.dumps(payload))
    assert validated.abstract == opening
    _, plan = fast_package()
    plan_payload = plan.model_dump()
    plan_payload["abstract"] = opening
    for model in (papers.LongPaperPlan, papers.FastLongPaperPlan):
        parsed = model.model_validate_json(json.dumps(plan_payload))
        assert parsed.abstract == opening
    for model in (papers.PaperDraft, papers.LongPaperPlan, papers.FastLongPaperPlan):
        schema = papers._paper_response_schema(model)
        wire = schema["properties"]["abstract"]
        assert wire["minLength"] == 80 and "maxLength" not in wire
        assert model.model_json_schema()["properties"]["abstract"]["maxLength"] == 8000
    payload["abstract"] = "A" * 8001
    try:
        papers.PaperDraft.model_validate_json(json.dumps(payload))
    except ValidationError:
        pass
    else:
        raise AssertionError("Opening exceeded the runtime safety bound")
    tex = papers._tex(validated, [], "a" * 64, editorial_revision=True)
    assert tail in tex
    # Legacy accepted, truncated checkpoints are preserved byte-for-byte;
    # we cannot infer the missing clause from an incomplete saved response.
    payload["abstract"] = opening[:1600]
    legacy = papers.PaperDraft.model_validate_json(json.dumps(payload))
    assert legacy.abstract == opening[:1600]


def test_strict_paper_schemas_require_all_properties() -> None:
    # Pydantic's default_factory fields are optional in its validation schema;
    # Responses strict JSON rejects them unless they are marked required.
    raw = papers.EvidenceBatchResult.model_json_schema()
    assert "covered_field_refs" not in raw["required"]
    assert "omitted_fields" not in raw["required"]

    for model in (
        papers.PaperDraft,
        papers.EvidenceBatchResult,
        papers.LongPaperPlan,
        papers.LongSectionDraft,
    ):
        schema = papers._paper_response_schema(model)

        def validate(node: Any) -> None:
            if isinstance(node, dict):
                assert "default" not in node
                if node.get("type") == "object" and "properties" in node:
                    assert set(node["required"]) == set(node["properties"])
                    assert node["additionalProperties"] is False
                for value in node.values():
                    validate(value)
            elif isinstance(node, list):
                for item in node:
                    validate(item)

        validate(schema)

    normalized = papers._paper_response_schema(papers.EvidenceBatchResult)
    assert set(normalized["required"]) == set(normalized["properties"])
    # Do not change the application's Pydantic parsing/default semantics.
    parsed = papers.EvidenceBatchResult(notes=[], conflicts_or_gaps=[])
    assert parsed.covered_field_refs == [] and parsed.omitted_fields == []


def test_long_section_wire_schema_finishes_with_primary_prose() -> None:
    """Keep the simple typed contract established by the isolated live probe.

    With prose first, Sol/Medium twice generated a complete paragraphs array,
    then tables=[], followed by unbounded formatting whitespace before the
    required examples field. Emitting supporting fields first completed cleanly.
    """
    with_visuals = papers._paper_response_schema(papers.LongSectionDraft, include_diagrams=True)
    without_visuals = papers._paper_response_schema(papers.LongSectionDraft, include_diagrams=False)
    assert list(with_visuals["properties"]) == ["tables", "examples", "paragraphs"]
    assert with_visuals["required"] == list(with_visuals["properties"])
    assert list(without_visuals["properties"]) == ["examples", "paragraphs"]
    assert without_visuals["required"] == list(without_visuals["properties"])
    assert "PaperTable" in with_visuals.get("$defs", {})
    assert "PaperTable" not in without_visuals.get("$defs", {})
    for enabled, original, order in (
        (True, with_visuals, ["examples", "tables", "paragraphs"]),
        (False, without_visuals, ["paragraphs", "examples"]),
    ):
        recovery = papers._paper_response_schema(
            papers.LongSectionDraft, include_diagrams=enabled, section_stall_recovery=True
        )
        assert list(recovery["properties"]) == recovery["required"] == order
        # Order alone changes; compare all nested constraints and required keys.
        assert {**recovery, "required": original["required"]} == original

    # Persisted drafts and explicitly authored examples remain ordinary
    # validated models, with no synthesized or discarded content.
    draft = papers.LongSectionDraft(
        paragraphs=["An evidence-linked section explains the result."],
        tables=[
            papers.PaperTable(
                caption="Source-linked comparison of allowed and denied requests",
                headers=["Decision", "Outcome"],
                rows=[["Allowed", "Admitted"], ["Denied", "Rejected"]],
                evidence_refs=["source:R1"],
                claim_ids=["C3"],
            )
        ],
        examples=[
            papers.PaperExample(
                title="Illustration",
                text="This is a concrete, source-linked illustrative example.",
                claim_ids=["C3"],
                after_paragraph=1,
            )
        ],
    )
    restored = papers.LongSectionDraft.model_validate_json(draft.model_dump_json())
    assert restored == draft
    assert len(restored.tables) == len(restored.examples) == 1
    assert list(json.loads(draft.model_dump_json())) == ["tables", "examples", "paragraphs"]


def test_paper_stage_accepts_completed_chatgpt_stream_with_trailing_usage() -> None:
    """Trailing usage bookkeeping must not invalidate a paid completed stage."""
    stage_text = json.dumps(
        {
            "notes": [],
            "conflicts_or_gaps": [],
            "covered_field_refs": [],
            "omitted_fields": [],
        }
    )
    stage_response = {
        "id": "resp-evidence-fixture",
        "status": "completed",
        "model": "gpt-6.1-sol",
        "output": [],
    }
    events = [
        {
            "type": "response.created",
            "sequence_number": 0,
            "response": {"id": stage_response["id"]},
        },
        {"type": "response.output_text.delta", "sequence_number": 1, "delta": stage_text},
        {"type": "response.completed", "sequence_number": 2, "response": stage_response},
        {
            "type": "response.usage",
            "sequence_number": 3,
            "usage": {"input_tokens": 32, "output_tokens": 17},
        },
    ]
    sent: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        stream = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(stream + "data: [DONE]\n\n").encode(),
        )

    real_client = httpx.AsyncClient
    with patch(
        "sigma.papers.httpx.AsyncClient",
        side_effect=lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    ):
        result, model = asyncio.run(
            papers._provider_structured(
                {"fields": []},
                {"mode": "chatgpt", "token": "fixture"},
                {"model": "gpt-6.1-sol", "reasoning_effort": "high"},
                instructions="Extract a bounded evidence index.",
                schema_name="sigma_paper_evidence_batch",
                response_model=papers.EvidenceBatchResult,
            )
        )

    assert model == "gpt-6.1-sol"
    assert isinstance(result, papers.EvidenceBatchResult)
    assert result.notes == [] and result.covered_field_refs == []
    assert len(sent) == 1
    assert sent[0]["stream"] is True and "max_output_tokens" not in sent[0]
    assert sent[0]["text"]["format"]["strict"] is True


def test_long_tex_compiler_source_bound_is_configurable() -> None:
    with patch("sigma.project_reports.shutil.which", return_value="tectonic-fixture"):
        try:
            papers._compile_pdf("x" * 101, max_source_bytes=100)
        except RuntimeError as exc:
            assert "100 byte source limit" in str(exc)
        else:
            raise AssertionError("The TeX compiler must enforce the configured source bound")


def test_paper_compiler_hints_keep_raw_tex_private() -> None:
    assert (
        papers._paper_pdf_compiler_hint(
            [], RuntimeError("PDF export requires Tectonic. Install Tectonic and retry.")
        )
        == "Tectonic is not installed or is not on PATH"
    )
    assert (
        papers._paper_pdf_compiler_hint(
            ["SIGMA compiler category: missing math-mode delimiter near TeX line 88"],
            RuntimeError("PRIVATE AUTHOR CONTENT"),
        )
        == "missing math-mode delimiter near TeX line 88"
    )
    assert papers._paper_pdf_compiler_hint([], RuntimeError("PRIVATE AUTHOR CONTENT")) is None


def test_one_shot_draft_is_reused_after_pdf_compilation_failure() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "one-shot-recovery.sigma"
        initialize_project(
            path, "One-shot recovery", "Preserve this paper draft", research_mode="mathematical"
        )
        view = inspect_project(path)
        credential = {"identity": "chatgpt:fixture", "mode": "chatgpt", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
        }
        provider_calls = 0
        compile_calls = 0
        provider_started = asyncio.Event()
        allow_provider = asyncio.Event()
        first_events: list[papers.PaperProgressEvent] = []
        retry_events: list[papers.PaperProgressEvent] = []

        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def structured(context, _account, settings, **kwargs):
            editorial = editorial_fixture.respond(context, **kwargs)
            if editorial is not None:
                return editorial
            if kwargs.get("schema_name") == "sigma_tex_proofread_patches":
                return (
                    kwargs["response_model"].model_validate({"corrections": []}),
                    settings["model"],
                )
            raise AssertionError(
                f"Unexpected structured provider schema: {kwargs.get('schema_name')}"
            )

        async def fake_provider(context, *_args):
            nonlocal provider_calls
            provider_calls += 1
            if provider_calls == 1:
                provider_started.set()
                await allow_provider.wait()
            project_source = next(
                source["id"] for source in context["sources"] if source["kind"] == "project"
            )
            authored = draft(project_source)
            table = papers.PaperTable(
                caption="Saved quantitative comparison retained through checkbox changes.",
                headers=["Route", "Evidence"],
                rows=[["Campus", "Frozen"], ["Approved frontier", "Frozen"]],
                evidence_refs=[project_source],
                claim_ids=["C1"],
            )
            figure = papers.PaperDiagram(
                caption="Saved policy decision flow for the frozen project evidence.",
                nodes=[
                    papers.DiagramNode(id="task", label="Research task"),
                    papers.DiagramNode(id="policy", label="Policy gate"),
                ],
                edges=[papers.DiagramEdge(source="task", target="policy", label="classify")],
                evidence_refs=[project_source],
                claim_ids=["C1"],
            )
            authored = authored.model_copy(
                update={
                    "diagrams": [figure],
                    "sections": [
                        authored.sections[0].model_copy(update={"tables": [table]}),
                        authored.sections[1],
                    ],
                }
            )
            return authored, config["model"]

        def fail_compile_visual_and_fallback(_tex, **_kwargs):
            nonlocal compile_calls
            compile_calls += 1
            if compile_calls == 2:
                # Fail the first final compilation after editorial acceptance.
                # The accepted manuscript must remain unchanged for recovery.
                raise RuntimeError("fixture compiler unavailable for an unrelated reason")
            return b"%PDF-fixture"

        with (
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)),
            patch.object(
                papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
            ),
            patch.object(papers, "_provider", new=fake_provider),
            patch.object(papers, "_provider_structured", new=structured),
            patch.object(papers, "_compile_pdf", new=fail_compile_visual_and_fallback),
            mock_pdf_inspection(),
        ):

            async def first_attempt() -> None:
                async def collect(event: papers.PaperProgressEvent) -> None:
                    first_events.append(event)

                task = asyncio.create_task(
                    papers.generate(
                        str(path), credential["identity"], view.project.id, progress=collect
                    )
                )
                # This is a mocked, bounded provider-start wait, not an inference timeout.
                # Shared CI runners can take more than two seconds to schedule the task.
                await asyncio.wait_for(provider_started.wait(), timeout=15)
                live = papers.progress_status(str(path))
                assert live is not None and live["status"] == "active", live
                assert live["stage"] == "writing", live
                checkpoint = papers._load_work(str(path))
                assert checkpoint is not None
                assert checkpoint["progress"]["stage"] == "writing"
                await asyncio.sleep(1.05)
                live = papers.progress_status(str(path))
                assert live is not None and live["elapsed_seconds"] >= 1, live
                allow_provider.set()
                try:
                    await task
                except ProjectError as exc:
                    assert "PDF compilation failed after editorial acceptance" in str(exc)
                    assert compile_calls == 2
                else:
                    raise AssertionError("The unrecoverable compile failure must be surfaced")

            asyncio.run(first_attempt())
            failed_progress = papers.progress_status(str(path))
            assert failed_progress is not None and failed_progress["status"] == "failed"
            assert failed_progress["stage"] == "compile"

            checkpoint = papers._load_work(str(path))
            assert checkpoint is not None and checkpoint["kind"] == "one_shot"
            assert checkpoint["provider_calls"] == 1
            assert checkpoint["one_shot_draft"]["diagrams"]
            assert checkpoint["one_shot_draft"]["sections"][0]["tables"]
            preflight = papers.preflight(
                str(path),
                expected_project_id=view.project.id,
                expected_binding=credential["identity"],
                mode=credential["mode"],
                model=config["model"],
                reasoning_effort=config["reasoning_effort"],
            )
            assert preflight["draft_recovery_available"] is True
            assert preflight["provider_calls_remaining"] == 0
            assert preflight["maximum_provider_calls"] == 0
            with patch.object(
                papers, "_provider", side_effect=AssertionError("cached draft must be reused")
            ):

                async def resume() -> dict:
                    async def collect(event: papers.PaperProgressEvent) -> None:
                        retry_events.append(event)

                    return await papers.generate(
                        str(path),
                        credential["identity"],
                        view.project.id,
                        progress=collect,
                    )

                result = asyncio.run(resume())

        saved = papers.get_paper(str(path), result["paper_id"])
        assert provider_calls == 1
        assert compile_calls == 3
        assert saved["generation"]["proofreading"]["provider_calls_attempted"] == 1
        expected_provider_calls = 2 + len(editorial_fixture.calls)
        assert saved["generation"]["provider_calls_attempted"] == expected_provider_calls
        assert saved["generation"]["provider_calls_lifetime_total"] == expected_provider_calls
        assert saved["generation"]["include_diagrams_and_tables"] is True
        assert saved["draft"]["diagrams"]
        assert saved["draft"]["sections"][0]["tables"]
        assert r"\usepackage{tikz}" in saved["tex_source"]
        assert r"\begin{table}" in saved["tex_source"]
        assert r"\begin{tabular}" in saved["tex_source"]
        assert r"\end{tabular}" in saved["tex_source"]
        assert r"\begin{abstract}" in saved["tex_source"]
        assert papers._load_work(str(path)) is None
        assert len(papers.list_papers(str(path))) == 1
        # A one-shot provider response has no known partial section total.
        # Once the complete draft is saved, the real total appears before
        # validation and survives a failed PDF compilation.
        writing = next(item for item in first_events if item["stage"] == "writing")
        assert writing["current"] is None and writing["total"] is None
        sections = [item for item in first_events if item["stage"] == "sections"]
        assert len(sections) == 1
        assert sections[0]["current"] == sections[0]["total"] == len(saved["draft"]["sections"])
        assert sections[0].get("sections_total") == len(saved["draft"]["sections"])
        assert failed_progress["sections_total"] == len(saved["draft"]["sections"])
        # The complete one-shot draft and section total were already checkpointed
        # before the failed compile. Resume starts at scoring/finishing, not section writing.
        resumed_sections = [item for item in retry_events if item["stage"] == "sections"]
        assert not resumed_sections
        first_stages = [event["stage"] for event in first_events if event["state"] == "active"]
        assert first_stages.index("validation") < first_stages.index("proofreading")
        assert first_stages.index("proofreading") < first_stages.index("compile")
        assert retry_events[-3]["stage"] in {"score_failed", "scoring"}
        assert retry_events[-2]["stage"] == "finishing"
        assert retry_events[-1]["stage"] == "complete"
        assert retry_events[-1]["state"] == "complete"
        assert retry_events[-1]["elapsed_seconds"] >= first_events[-1]["elapsed_seconds"]


def test_proofreading_option_changes_keep_per_render_and_cumulative_call_counts() -> None:
    """Repeated TeX option changes retain drafts and count each paid call once."""
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "proofreading-render-call-accounting.sigma"
        initialize_project(
            path,
            "Proofreading accounting",
            "Keep the saved paper draft.",
            research_mode="mathematical",
        )
        view = inspect_project(path)
        credential = {"identity": "fixture:account", "mode": "api_key", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "fixture-model",
            "reasoning_effort": "high",
        }
        project_package, _ = papers._snapshot(str(path))
        project_ref = next(
            item["id"] for item in project_package["sources"] if item["kind"] == "project"
        )
        authored = draft(project_ref)
        authored = authored.model_copy(
            update={
                "diagrams": [
                    papers.PaperDiagram(
                        caption="Evidence flow for the saved project.",
                        nodes=[
                            papers.DiagramNode(id="source", label="Source"),
                            papers.DiagramNode(id="claim", label="Claim"),
                        ],
                        edges=[papers.DiagramEdge(source="source", target="claim")],
                        evidence_refs=[project_ref],
                        claim_ids=["C1"],
                    )
                ]
            }
        )
        author_calls = 0
        proofreading_calls = 0
        final_compile_renders: set[int] = set()
        render_attempt = 0
        compilation_stage = ""
        diagnostic_sources: list[str] = []
        compile_stage_events: list[tuple[str, int]] = []
        diagnostic_render_attempts: list[int] = []
        failed_final_compile_attempts: list[int] = []
        successful_final_compile_attempts: list[int] = []
        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def author(_context, *_args):
            nonlocal author_calls
            author_calls += 1
            return authored, config["model"]

        async def proofreader(value, _binding, _settings, **kwargs):
            nonlocal proofreading_calls
            editorial = editorial_fixture.respond(value, **kwargs)
            if editorial is not None:
                return editorial
            proofreading_calls += 1
            return papers.TeXProofreadResult(corrections=[]), config["model"]

        def split_tex(tex: str) -> list[tuple[int, int]]:
            middle = len(tex) // 2
            return [(0, middle), (middle, len(tex))]

        def intermittent_compile(tex: str, **_kwargs) -> bytes:
            compile_stage_events.append((compilation_stage, render_attempt))
            if compilation_stage == "proofreading":
                diagnostic_render_attempts.append(render_attempt)
                diagnostic_sources.append(tex)
                return b"%PDF-diagnostics-fixture"
            assert compilation_stage == "compile"
            final_compile_renders.add(render_attempt)
            if render_attempt <= 2:
                failed_final_compile_attempts.append(render_attempt)
                raise RuntimeError("fixture final compile failure; preserve checkpoint")
            successful_final_compile_attempts.append(render_attempt)
            return b"%PDF-final-fixture"

        async def run(*, details: bool = False, diagrams: bool = True, notes: bool = False):
            nonlocal render_attempt
            render_attempt += 1

            async def progress(event: papers.PaperProgressEvent) -> None:
                nonlocal compilation_stage
                compilation_stage = event["stage"]

            with (
                patch.object(
                    papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)
                ),
                patch.object(
                    papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
                ),
                patch.object(papers, "_provider", new=author),
                patch.object(papers, "_provider_structured", new=proofreader),
                patch.object(papers, "_tex_chunks", new=split_tex),
                patch.object(papers, "_compile_pdf", new=intermittent_compile),
                mock_pdf_inspection(),
            ):
                return await papers.generate(
                    str(path),
                    credential["identity"],
                    view.project.id,
                    progress=progress,
                    include_research_details=details,
                    include_diagrams=diagrams,
                    include_validation_notes=notes,
                )

        async def exercise() -> dict[str, Any]:
            for options in (
                {"details": False, "diagrams": True, "notes": False},
                {"details": True, "diagrams": True, "notes": True},
            ):
                try:
                    await run(**options)
                except ProjectError as exc:
                    assert "PDF compilation failed" in str(exc)
                else:
                    raise AssertionError("The first two versions must preserve resumable work")
                checkpoint = papers._load_work(str(path))
                assert checkpoint is not None
                assert checkpoint["proofreading"]["provider_calls_attempted"] == 2
                expected_prior = 0 if options["details"] is False else 2
                assert checkpoint["proofreading_calls_prior"] == expected_prior, (
                    options,
                    checkpoint["proofreading_calls_prior"],
                    expected_prior,
                    compile_stage_events,
                    len(editorial_fixture.calls),
                )
            preflight = papers.preflight(
                str(path),
                expected_project_id=view.project.id,
                expected_binding=credential["identity"],
                mode=credential["mode"],
                model=config["model"],
                reasoning_effort=config["reasoning_effort"],
            )
            assert preflight["draft_recovery_available"] is True
            assert preflight["provider_calls_attempted"] == 5 + len(editorial_fixture.calls)
            assert preflight["provider_calls_lifetime_total"] == 5 + len(editorial_fixture.calls)
            return await run(details=False, diagrams=True, notes=False)

        result = asyncio.run(exercise())
        saved = papers.get_paper(str(path), result["paper_id"])
        assert author_calls == 1, "Option changes must reuse the saved authored draft."
        assert proofreading_calls == 6  # two bounded chunks for each TeX rendering
        assert final_compile_renders == {1, 2, 3}
        assert diagnostic_render_attempts == [1, 2, 3], compile_stage_events
        assert set(failed_final_compile_attempts) == {1, 2}, compile_stage_events
        assert successful_final_compile_attempts == [3], compile_stage_events
        assert all(stage in {"proofreading", "compile"} for stage, _ in compile_stage_events)
        # Every final-stage invocation for the first two generations fails,
        # including a possible authored-TeX fallback; diagnostic compiles never
        # consume the injected publication failure.
        assert all(render in {1, 2} for render in failed_final_compile_attempts)
        assert len(diagnostic_sources) == 3
        assert diagnostic_sources[0] == diagnostic_sources[2]
        assert diagnostic_sources[0] != diagnostic_sources[1]
        assert saved["generation"]["proofreading"]["provider_calls_current_render"] == 2
        assert saved["generation"]["proofreading"]["prior_render_provider_calls"] == 4
        assert saved["generation"]["proofreading"]["provider_calls_attempted"] == 6
        assert saved["generation"]["provider_calls_attempted"] == 7 + len(editorial_fixture.calls)
        assert saved["generation"]["provider_calls_lifetime_total"] == 7 + len(
            editorial_fixture.calls
        )
        assert saved["generation"]["include_validation_notes"] is False
        assert saved["generation"]["include_diagrams_and_tables"] is True
        assert papers._load_work(str(path)) is None


def test_diagram_compile_fallback_preserves_evidence_tables_and_provider_accounting() -> None:
    """A post-acceptance TikZ failure preserves the accepted manuscript for recovery."""
    _exercise_diagram_compile_fallback(mixed=False)
    _exercise_diagram_compile_fallback(mixed=True)


def _exercise_diagram_compile_fallback(*, mixed: bool) -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "diagram-compile-fallback.json"
        view = initialize_project(
            path, "Diagram fallback", "Preserve the paper evidence.", research_mode="mathematical"
        )
        credential = {"identity": "fixture:account", "mode": "api_key", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "fixture-model",
            "reasoning_effort": "high",
        }
        package, _snapshot_hash = papers._snapshot(str(path))
        project_ref = next(
            source["id"] for source in package["sources"] if source["kind"] == "project"
        )
        figure = papers.PaperDiagram(
            caption="Illustrative evidence boundary for the saved research.",
            nodes=[
                papers.DiagramNode(id="source", label="Saved source"),
                papers.DiagramNode(id="claim", label="Claim register"),
            ],
            edges=[papers.DiagramEdge(source="source", target="claim", label="supports")],
            evidence_refs=[project_ref],
            claim_ids=["C1"],
        )
        table = papers.PaperTable(
            caption="Bounded evidence summary for the saved project.",
            headers=["Record", "Status", "Note"],
            # Exercise the longtable fallback rather than the compact-table path.
            rows=[[f"Project question {index}", "Saved", "Frozen"] for index in range(6)],
            evidence_refs=[project_ref],
            claim_ids=["C1"],
        )
        authored = draft(project_ref).model_copy(
            update={
                "diagrams": [figure],
                "sections": [
                    draft(project_ref).sections[0].model_copy(update={"tables": [table]}),
                    draft(project_ref).sections[1],
                ],
            }
        )
        text_figure = figure
        if mixed:
            text_figure = figure.model_copy(
                update={
                    "caption": "Reciprocal review relationships in the saved evidence.",
                    "edges": [
                        *figure.edges,
                        papers.DiagramEdge(source="claim", target="source", label="Reviews"),
                    ],
                }
            )
            authored = authored.model_copy(update={"diagrams": [figure, text_figure]})
        provider_calls = 0
        compile_tex: list[str] = []
        successful_tex: list[str] = []
        successful_pdf: list[bytes] = []
        fallback_diagnostics: list[str] = []
        real_compile = papers._compile_pdf
        real_tex = papers._tex

        async def fake_provider(_context, *_args):
            nonlocal provider_calls
            provider_calls += 1
            return authored, config["model"]

        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def fake_proofreader(_context, *_args, **kwargs):
            editorial = editorial_fixture.respond(_context, **kwargs)
            if editorial is not None:
                return editorial
            if r"\\alpha" not in _context["exact_tex_chunk"]:
                return papers.TeXProofreadResult(corrections=[]), config["model"]
            return (
                papers.TeXProofreadResult(
                    corrections=[
                        papers.TeXCorrection(
                            category="math_notation",
                            find=r"\\alpha",
                            replace=r"\alpha",
                            rationale="Remove an accidental extra escape in math mode.",
                        )
                    ]
                ),
                config["model"],
            )

        def tex_with_mechanical_defect(*args, **kwargs):
            source = real_tex(*args, **kwargs)
            if mixed and r"\begin{tikzpicture}" not in source:
                return source
            return source.replace(r"\end{document}", r"$\\alpha=3$" + "\n" + r"\end{document}")

        def fail_diagram_then_compile(tex: str, **kwargs):
            compile_tex.append(tex)
            if len(compile_tex) <= 2:
                # Each proofreading pass compiles a temporary diagnostic fixture:
                # the provider receives the generated source next.
                return b"%PDF-initial-diagnostic-fixture"
            if len(compile_tex) == 3:
                assert r"$\alpha=3$" in tex
                assert r"\begin{tikzpicture}" in tex
                if diagnostics := kwargs.get("diagnostics"):
                    diagnostics.append(
                        "error: report.tex: Package pgfkeys Error: TikZ node geometry failed."
                    )
                raise RuntimeError("Package pgfkeys Error: TikZ node geometry failed.")
            if mixed:
                assert "Reciprocal review relationships in the saved evidence." in tex
                assert "Reviews" in tex
            else:
                assert r"$\alpha=3$" in tex, "fallback must retain accepted math correction"
                assert r"\\alpha" not in tex
            assert r"\begin{tikzpicture}" not in tex
            assert r"\usepackage{tikz}" not in tex
            successful_tex.append(tex)
            kwargs["diagnostics"] = fallback_diagnostics
            pdf = real_compile(tex, **kwargs) if shutil.which("tectonic") else b"%PDF-fixture"
            successful_pdf.append(pdf)
            return pdf

        async def run() -> dict[str, Any]:
            with (
                patch.object(
                    papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)
                ),
                patch.object(
                    papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
                ),
                patch.object(papers, "_provider", new=fake_provider),
                patch.object(papers, "_provider_structured", new=fake_proofreader),
                patch.object(papers, "_paper_render_revision", return_value=10 if mixed else 9),
                patch.object(papers, "_tex", new=tex_with_mechanical_defect),
                patch.object(papers, "_compile_pdf", new=fail_diagram_then_compile),
                mock_pdf_inspection(),
            ):
                return await papers.generate(
                    str(path),
                    credential["identity"],
                    view.project.id,
                    editorial_attention="document",
                )

        try:
            asyncio.run(run())
        except ProjectError as exc:
            assert "PDF compilation failed after editorial acceptance" in str(exc)
        else:
            raise AssertionError(
                "A diagnosed TikZ failure must not silently remove an editorially accepted diagram"
            )

        # The accepted manuscript remains the recovery checkpoint. A text-only
        # version would be a different manuscript and cannot be published without
        # another editorial assessment and validation.
        work = papers._load_work(str(path))
        assert work is not None
        assert work["editorial_stage_version"] == 1
        assert work.get("editorial_revision") is not None
        retained = papers.PaperDraft.model_validate(work["validated_draft"])
        expected_diagrams = [figure, text_figure] if mixed else [figure]
        assert retained.diagrams == expected_diagrams
        assert retained.sections[0].tables
        assert len(compile_tex) == 3
        assert not successful_tex
        assert r"\begin{tikzpicture}" in compile_tex[2]
        assert r"\usepackage{tikz}" in compile_tex[2]
        assert work.get("visual_selection", {}).get("compile_fallback") is None


def test_unrelated_compile_failure_does_not_remove_valid_diagrams() -> None:
    """Only a diagnosed TikZ/PGF error is eligible for the text-only fallback."""
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "unrelated-compile-failure.json"
        view = initialize_project(
            path, "Unrelated compile failure", "Keep the diagram.", research_mode="mathematical"
        )
        credential = {"identity": "fixture:account", "mode": "api_key", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "fixture-model",
            "reasoning_effort": "high",
        }
        package, _ = papers._snapshot(str(path))
        project_ref = next(
            source["id"] for source in package["sources"] if source["kind"] == "project"
        )
        authored = draft(project_ref).model_copy(
            update={
                "diagrams": [
                    papers.PaperDiagram(
                        caption="Illustrative evidence boundary for the saved research.",
                        nodes=[
                            papers.DiagramNode(id="source", label="Saved source"),
                            papers.DiagramNode(id="claim", label="Claim register"),
                        ],
                        edges=[papers.DiagramEdge(source="source", target="claim")],
                        evidence_refs=[project_ref],
                        claim_ids=["C1"],
                    )
                ]
            }
        )
        compile_calls = 0

        async def fake_provider(_context, *_args):
            return authored, config["model"]

        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def structured(context, _account, settings, **kwargs):
            editorial = editorial_fixture.respond(context, **kwargs)
            if editorial is not None:
                return editorial
            if kwargs.get("schema_name") == "sigma_tex_proofread_patches":
                response_model = kwargs["response_model"]
                return response_model.model_validate({"corrections": []}), settings["model"]
            raise AssertionError(
                f"Unexpected structured provider schema: {kwargs.get('schema_name')}"
            )

        def unrelated_failure(_tex: str, **kwargs):
            nonlocal compile_calls
            compile_calls += 1
            if compile_calls == 1:
                return b"%PDF-initial-fixture"
            if diagnostics := kwargs.get("diagnostics"):
                diagnostics.append("error: report.tex: Missing $ inserted.")
            raise RuntimeError("Tectonic failed: Missing $ inserted.")

        async def run() -> None:
            with (
                patch.object(
                    papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)
                ),
                patch.object(
                    papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
                ),
                patch.object(papers, "_provider", new=fake_provider),
                patch.object(papers, "_provider_structured", new=structured),
                patch.object(papers, "_compile_pdf", new=unrelated_failure),
                mock_pdf_inspection(),
            ):
                await papers.generate(str(path), credential["identity"], view.project.id)

        try:
            asyncio.run(run())
        except ProjectError as exc:
            assert "PDF compilation failed" in str(exc)
        else:
            raise AssertionError("An unrelated TeX error must remain a recoverable failure")
        checkpoint = papers._load_work(str(path))
        assert checkpoint is not None
        assert checkpoint["one_shot_draft"]["diagrams"]
        assert compile_calls == 2, "The unsafe text-only fallback must not be attempted"
        assert papers.list_papers(str(path)) == []


def test_research_details_toggle_preserves_science_and_opt_in_diagnostics() -> None:
    """Extra diagnostics are opt-in; scientific caveats remain in both papers."""
    paper = draft()
    snapshot = "c" * 64
    obligation = [
        {
            "status": "Not listed by author; not presumed resolved",
            "source_refs": ["session:one"],
            "text": "Confirm the missing proof step.",
        }
    ]
    records = [
        {
            "source_ref": "session:one",
            "field": "skeptic_objections",
            "content": "This objection remains unresolved.",
        }
    ]
    opts = {
        "math_style": True,
        "obligation_reconciliation": obligation,
        "integrity_records": records,
    }
    concise = papers._tex(
        paper,
        ["A validator recorded an unsupported citation."],
        snapshot,
        include_research_details=False,
        **opts,
    )
    detailed = papers._tex(
        paper,
        ["A validator recorded an unsupported citation."],
        snapshot,
        include_research_details=True,
        include_claim_details=True,
        include_validation_notes=True,
        include_research_excerpts=True,
        **opts,
    )
    for required in (
        r"\begin{abstract}",
        r"\section{Interpretation}",
        r"\section{Open obligations}",
        r"\section{Verification status and limitations}",
        r"\section{Conclusion}",
        "This paper does not establish a formal proof.",
    ):
        assert required in concise and required in detailed, required
    for diagnostic in (
        r"\section{Claim and source notes}",
        r"\section{Issues found (diagnostic data)}",
        r"\section{Structured reasoning and review records}",
        r"\section{Publication references used}",
        "Validation:",
        "Snapshot SHA-256",
        r"\section*{Evidence and authorship note}",
    ):
        assert diagnostic not in concise, diagnostic
        assert diagnostic in detailed, diagnostic
    assert "Confirm the missing proof step." not in concise
    assert "Confirm the missing proof step." in detailed
    assert r"\section*{Evidence and authorship note}" not in concise


def test_display_math_is_rendered_and_escaped_equations_are_safely_recovered() -> None:
    r"""Regression: nonconsecutive-subset paper printed \[...\] equations as prose."""
    root_filter = (
        "\\[\n"
        r"a_n=\frac{P_n(1)+P_n(\omega)+P_n(\omega^2)}{3}."
        "\n\\]"
    )
    recurrence = (
        "\\[\n"
        r"a_{n+12}-5a_{n+9}+2a_{n+6}+5a_{n+3}+a_n=0."
        "\n\\]"
    )
    for source in (root_filter, recurrence):
        # Render genuine author math before the generic prose escaper runs.
        assert papers._latex_prose(source, display_long_math=True) == source
        assert r"\textbackslash{}[" not in papers._latex_prose(source)
        # The previously shipped PDF had this exact text-escaped shape.
        escaped = papers._latex(source).replace(r"\_", r"\_\allowbreak{}")
        assert r"\textbackslash{}[" in escaped
        restored, count = papers._restore_escaped_math_in_tex(escaped)
        assert count == 1
        assert restored == source
        assert not any(
            "display-math" in warning or "Math delimiter" in warning
            for warning in papers._tex_static_diagnostics(restored)
        )
        assert any("display-math" in x for x in papers._tex_static_diagnostics(escaped))
    assert papers._latex_prose(r"The identity \(a_n=3\) holds.") == (r"The identity $a_n=3$ holds.")
    assert papers._latex_prose("$" * 2 + "a_n=3" + "$" * 2) == r"\[a_n=3\]"
    # Never activate model-authored arbitrary TeX commands during recovery.
    unsafe = r"\[\input{private_file}\]"
    escaped_unsafe = papers._latex(unsafe)
    assert papers._latex_prose(unsafe) == escaped_unsafe
    unchanged, count = papers._restore_escaped_math_in_tex(escaped_unsafe)
    assert unchanged == escaped_unsafe
    assert count == 0


def test_editorial_revision_local_numbering_and_claim_status() -> None:
    """Synthetic empirical controls; never use the operator's private manuscript."""
    from sigma import editorial_guide, publication_audit

    caveat = (
        "The uniform estimate is still missing because the boundary hypothesis remains unresolved."
    )
    unique = "A separate endpoint case requires a proof."
    base = draft()
    raw = base.model_dump()
    raw["abstract"] += " " + caveat
    raw["problem_framing"] = [caveat, "We use the mandatory calibration example."]
    raw["sections"][0]["paragraphs"] = [
        "Lemma 1.1. The sum of two even integers is even.",
        r"Write $a=2m$ and $b=2n$; hence $a+b=2(m+n)$.",
    ]
    raw["sections"][1]["paragraphs"] = [
        "Proposition 2.1 (closure under finite sums). Lemma 1.1 yields closure.",
        caveat,
    ]
    raw["limitations"] = [caveat, unique]
    raw["open_obligations"] = [unique]
    raw["conclusions"] = ["Proposition 2.1 follows by induction."]
    raw["claims"][0].update(
        status="derived",
        statement="Lemma 1.1 gives closure under addition of even integers.",
        reasoning="Write the two integers as twice integers and add them.",
    )
    paper = papers.PaperDraft.model_validate(raw)
    original = paper.model_dump()
    projected, diagnostics = publication_audit.local_numbering(original)
    assert diagnostics == []
    assert projected["sections"][0]["paragraphs"][0].startswith("Lemma 3.1.")
    assert projected["sections"][1]["paragraphs"][0].startswith(
        "Proposition 4.1 (closure under finite sums). Lemma 3.1"
    )
    assert projected["conclusions"] == ["Proposition 4.1 follows by induction."]
    assert projected["sections"][0]["paragraphs"][1] == original["sections"][0]["paragraphs"][1]
    assert projected["claims"][0]["status"] == "derived"
    assert projected["claims"][0]["evidence_refs"] == original["claims"][0]["evidence_refs"]
    assert publication_audit.local_numbering(projected) == (projected, [])
    assert paper.model_dump() == original
    review = publication_audit.editorial_warnings(original)
    assert any("mandatory calibration" in item for item in review)
    assert any("Substantial repeated sentence" in item for item in review)

    # Collisions and literal/attributed references are not silently edited.
    for extra in (
        "Lemma 1.1. A different result has the same inherited label.",
        'The historical quotation reads "Lemma 1.1".',
        "Theorem 9.9 follows from Lemma 3.1 of a different source.",
        "Lemma 1.1 of Smith is a different author's result.",
        "Smith's Lemma 1.1 gives another result.",
        "Lemma 1.1 (Smith, 1997) gives another result.",
        "According to Smith (1997), Lemma 1.1 gives a different result.",
        "Smith proved a different result in Lemma 1.1.",
        "The quoted passage reads 'Lemma 1.1'.",
        "The quoted passage reads ‘Lemma 1.1’.",
        "The literal label is ``Lemma 1.1``.",
        "The literal label is ```Lemma 1.1```.",
    ):
        ambiguous = copy.deepcopy(original)
        ambiguous["sections"][1]["paragraphs"].append(extra)
        unchanged, warnings = publication_audit.local_numbering(ambiguous)
        assert warnings and unchanged == ambiguous, extra

    tex = papers._tex(
        paper,
        [],
        "a" * 64,
        math_style=True,
        editorial_revision=True,
        include_claim_details=True,
        material_omissions=[{"field_ref": "fixture"}],
    )
    assert "Lemma 3.1." in tex and "Proposition 4.1 (closure" in tex
    assert "Lemma 1.1." not in tex and "Proposition 2.1 (closure" not in tex
    assert r"$a+b=2(m+n)$" in tex
    assert "Derivation presented; independent verification not established" in tex
    assert tex.count(unique) == 1
    assert r"\section{Open obligations}" not in tex
    assert "Some research evidence could not be included" in tex
    assert "omission ledger" not in tex
    assert paper.model_dump() == original
    legacy = papers._tex(paper, [], "a" * 64, math_style=True)
    assert "Lemma 1.1." in legacy
    assert r"\section{Open obligations}" in legacy
    assert editorial_guide.frozen_snapshot()["version"] == "1.3"

    # Status distinctions survive native schema validation and reference
    # repair; missing evidence still downgrades supported status, never promotes.
    for status in ("derived", "conditional", "proof_candidate", "conjecture"):
        raw["claims"][0]["status"] = status
        candidate = papers.PaperDraft.model_validate(raw)
        repaired = papers.PaperDraft.model_validate(
            papers._repair_paper_references(candidate, {"project:pid"})
        )
        assert repaired.claims[0].status == status
        package = {
            "sources": [
                {
                    "id": "project:pid",
                    "kind": "project",
                    "data": {
                        "verification_status": "incomplete",
                        "negative_findings": ["A counterexample contradicts a dependency."],
                    },
                }
            ],
        }
        warnings = papers._validate(candidate, package)
        if status in {"derived", "conditional"}:
            assert any(f"labeled {status}" in item and "incomplete" in item for item in warnings)
            assert any(
                f"labeled {status}" in item and "contradiction language" in item
                for item in warnings
            )
        assert candidate.claims[0].status == status
        unsupported = papers.PaperDraft.model_validate(
            papers._repair_paper_references(candidate, set())
        )
        expected = "unresolved" if status in {"derived", "conditional"} else status
        assert unsupported.claims[0].status == expected

    # A concise answer repeated only in abstract and conclusion is normal.
    minimal = {"abstract": caveat, "conclusions": [caveat], "sections": []}
    assert publication_audit.editorial_warnings(minimal) == []


def test_publication_paragraphs_math_and_bounded_optional_appendix() -> None:
    """Readable PDF prose without losing math or overflowing the evidence appendix."""
    source = " ".join(
        f"This is substantive statement {number}. It advances the argument." for number in range(32)
    )
    paragraphs = papers._publication_paragraphs(source)
    assert len(paragraphs) >= 2
    assert " ".join(paragraphs) == source

    math = papers._latex_prose(r"Use $\sum_{j=1}^k j^2$ and $\omega^3=1$.")
    assert r"$\sum_{j=1}^k j^2$" in math
    assert r"$\omega^3=1$" in math
    assert r"$\sum_{j=1}^k j^2$" in papers._latex_prose(r"$\sum_{j=1}^k j^2$")
    assert r"NF-$\kappa$B" in papers._latex_prose("NF-κB signaling")
    delta = r"$\delta=\beta_{46}-\beta_{40}$"
    integral = r"$P_i=\int_{1}^{6}N_i(t)\,dt$"
    assert delta in papers._latex_prose(delta)
    assert integral in papers._latex_prose(integral)

    paper = draft()
    sections = list(paper.sections)
    sections[0] = sections[0].model_copy(
        update={
            "heading": "3. Counting argument",
            "paragraphs": [
                "The construction satisfies the prescribed boundary condition.",
                "The next step requires a separate supporting argument.",
                source,
            ],
        }
    )
    paper = paper.model_copy(update={"sections": sections})
    integrity = [
        {
            "source_ref": f"session:{index}",
            "field": "proof_obligations",
            "content": {"excerpt": "An unresolved argument remains. " * 120},
        }
        for index in range(28)
    ]
    obligations = [
        {
            "text": f"Check the distinct boundary case {index}.",
            "source_refs": [f"session:{index}"],
            "status": "Not listed by author; not presumed resolved",
        }
        for index in range(28)
    ]
    tex = papers._tex(
        paper,
        [],
        "f" * 64,
        math_style=True,
        include_research_details=True,
        include_validation_notes=True,
        include_research_excerpts=True,
        integrity_records=integrity,
        integrity_excerpts=True,
        obligation_reconciliation=obligations,
    )
    assert r"\section{Counting argument}" in tex
    assert r"\section{3. Counting argument}" not in tex
    assert (
        "The construction satisfies the prescribed boundary condition.\n\n"
        "The next step requires a separate supporting argument."
    ) in tex
    assert tex.count(r"\subsection{Research excerpt ") == 16
    assert "further research records" in tex
    assert "further distinct obligations" in tex
    assert r"\begin{longtable}" not in tex
    assert len(tex) < 50_000


def test_snapshot_ignores_elapsed_projection_but_tracks_saved_evidence() -> None:
    export = {
        "project": {"id": "snapshot-project", "title": "Snapshot stability"},
        "research_sessions": [
            {
                "id": "paused-session",
                "status": "paused",
                "elapsed_seconds": 10,
                "updated_at": "2026-10-29T01:00:00+00:00",
                "outcome": {"summary": "Saved outcome"},
                "artifacts": [{"id": "finding-1", "claim": "Saved claim"}],
            }
        ],
        "agentic_runs": [],
    }
    original = json.loads(json.dumps(export))
    with patch("sigma.api.export_project_view", side_effect=[export, export, export]):
        first, first_hash = papers._snapshot("unused")
        first_claim = next(
            source
            for source in first["sources"]
            if source["id"] == "artifact:paused-session:finding-1"
        )["data"]["claim"]
        export["research_sessions"][0]["elapsed_seconds"] = 45
        export["research_sessions"][0]["updated_at"] = "2026-10-29T03:00:00+00:00"
        second, second_hash = papers._snapshot("unused")
        export["research_sessions"][0]["artifacts"][0]["claim"] = "Changed saved claim"
        _third, third_hash = papers._snapshot("unused")

    assert first_hash == second_hash
    assert third_hash != second_hash
    session_source = next(source for source in second["sources"] if source["kind"] == "session")
    assert "elapsed_seconds" not in session_source["data"]
    assert "updated_at" not in session_source["data"]
    assert original["research_sessions"][0]["artifacts"][0]["claim"] == "Saved claim"
    assert first_claim == "Saved claim"


def test_api_disconnect_preserves_running_paper_until_explicit_cancel(path: Path) -> None:
    async def check() -> None:
        started = asyncio.Event()
        cancelled = asyncio.Event()
        credential = {"identity": "chatgpt:fixture", "mode": "chatgpt", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
        }
        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def slow_provider(*_args):
            started.set()
            try:
                await asyncio.sleep(20)
            finally:
                cancelled.set()

        queue = asyncio.Queue()
        body = {
            "path": str(path),
            "expected_project_id": inspect_project(path).project.id,
            "expected_binding": credential["identity"],
            "expected_snapshot_sha256": papers._snapshot(str(path))[1],
        }
        await queue.put(
            {"type": "http.request", "body": json.dumps(body).encode(), "more_body": False}
        )
        sent = []

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/projects/papers",
            "raw_path": b"/api/projects/papers",
            "query_string": b"",
            "root_path": "",
            "headers": [(b"host", b"testserver"), (b"content-type", b"application/json")],
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 1234),
        }
        with (
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)),
            patch.object(
                papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
            ),
            patch.object(papers, "_provider_structured", new=editorial_fixture.structured_provider),
            patch.object(papers, "_provider", new=slow_provider),
        ):
            serving = asyncio.create_task(app(scope, queue.get, send))
            await asyncio.wait_for(started.wait(), timeout=2)
            await queue.put({"type": "http.disconnect"})
            await asyncio.wait_for(serving, timeout=2)
            assert not cancelled.is_set(), "Browser disconnect must not cancel the provider"
            active_progress = papers.progress_status(str(path))
            assert active_progress is not None and active_progress["status"] == "active"
            # A separate authenticated request, not the SSE connection, cancels.
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                response = await client.post(
                    "/api/projects/papers/cancel",
                    json={
                        "path": str(path),
                        "expected_project_id": body["expected_project_id"],
                        "expected_binding": credential["identity"],
                    },
                )
            assert response.status_code == 200
            assert response.json()["cancelled"] is True
            await asyncio.wait_for(cancelled.wait(), timeout=2)
            await asyncio.sleep(0)
        assert papers.list_papers(str(path)) == []
        assert not papers._gate.locked()
        cancelled_progress = papers.progress_status(str(path))
        assert cancelled_progress is not None and cancelled_progress["status"] == "cancelled"

    asyncio.run(check())


def test_api_paper_stream_reports_progress_and_completion() -> None:
    async def check() -> None:
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "streamed.sigma"
            initialize_project(
                path, "Streamed paper", "A paper question", research_mode="mathematical"
            )
            project_id = inspect_project(path).project.id

            async def fake_generate(
                _path,
                _binding,
                _project_id,
                *,
                progress,
                force_long_form,
                expected_snapshot_sha256,
                include_research_details,
                include_claim_details,
                include_validation_notes,
                include_research_excerpts,
                include_diagrams,
                include_sigma_issues,
                authorized_recovery_section,
            ):
                assert authorized_recovery_section is None
                assert include_sigma_issues is False
                assert include_research_details is False
                assert include_claim_details is False
                assert include_validation_notes is False
                assert include_research_excerpts is False
                assert include_diagrams is True
                await progress(
                    {
                        "type": "progress",
                        "state": "milestone",
                        "stage": "evidence",
                        "current": 1,
                        "total": 2,
                        "started_at": "2026-01-01T00:00:00+00:00",
                        "elapsed_seconds": 1,
                    }
                )
                await asyncio.sleep(1.1)
                assert force_long_form is False
                assert len(expected_snapshot_sha256) == 64
                return {"paper_id": "fixture-paper"}

            heartbeat = {
                "status": "active",
                "stage": "evidence",
                "current": 1,
                "total": 2,
                "started_at": "2026-01-01T00:00:00+00:00",
                "elapsed_seconds": 2,
            }
            with (
                patch.object(papers, "generate", new=fake_generate),
                patch.object(papers, "progress_status", return_value=heartbeat),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://testserver"
                ) as client:
                    response = await client.post(
                        "/api/projects/papers",
                        json={
                            "path": str(path),
                            "expected_project_id": project_id,
                            "expected_binding": "chatgpt:fixture",
                            "expected_snapshot_sha256": "a" * 64,
                        },
                    )
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            assert '"stage":"evidence"' in response.text
            assert '"current":1' in response.text and '"total":2' in response.text
            assert '"type":"heartbeat"' in response.text
            assert '"elapsed_seconds":2' in response.text
            assert '"type": "complete"' in response.text or '"type":"complete"' in response.text

            async def stale_preflight(*_args, **_kwargs):
                raise papers.PaperSnapshotConflict("Research changed after paper preflight.")

            with patch.object(papers, "generate", new=stale_preflight):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://testserver"
                ) as client:
                    response = await client.post(
                        "/api/projects/papers",
                        json={
                            "path": str(path),
                            "expected_project_id": project_id,
                            "expected_binding": "chatgpt:fixture",
                            "expected_snapshot_sha256": "0" * 64,
                        },
                    )
            assert response.status_code == 200
            assert (
                '"provider_calls_attempted": 0' in response.text
                or '"provider_calls_attempted":0' in response.text
            )

    asyncio.run(check())


def test_paper_progress_endpoint_recovers_interrupted_checkpoint() -> None:
    async def check() -> None:
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / "interrupted.sigma"
            view = initialize_project(
                path,
                "Interrupted paper",
                "Recover saved paper progress",
                research_mode="mathematical",
            )
            state = papers._new_work("a" * 64, view.project.id, "b" * 64, "gpt-fixture", "high")
            state["progress"] = {
                "run_id": "c" * 32,
                "status": "running",
                "stage": "sections",
                "current": 2,
                "total": 4,
                "started_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:45+00:00",
                "elapsed_seconds": 45,
            }
            papers._save_work(str(path), state)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                response = await client.get(
                    "/api/projects/papers/progress", params={"path": str(path)}
                )
            assert response.status_code == 200, response.text
            progress = response.json()["progress"]
            assert progress.pop("detail").startswith(
                "The previous paper worker is no longer active"
            )
            assert progress == {
                "status": "interrupted",
                "stage": "sections",
                "current": 2,
                "total": 4,
                "started_at": "2026-01-01T00:00:00+00:00",
                "elapsed_seconds": 45,
                "run_id": "c" * 32,
                "model": "gpt-fixture",
                "reasoning_effort": "high",
            }

    asyncio.run(check())


def test_restart_uses_current_evidence_and_is_idempotent() -> None:
    """A stale dialog preflight must never trap a confirmed reset."""
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "stale-restart.sigma"
        view = initialize_project(
            path, "Stale restart", "Preserve saved research", research_mode="mathematical"
        )
        current_snapshot_sha256 = papers._snapshot(str(path))[1]
        old_snapshot_sha256 = "a" * 64
        stale_dialog_sha256 = "b" * 64
        assert current_snapshot_sha256 not in {old_snapshot_sha256, stale_dialog_sha256}

        credential = {"mode": "chatgpt", "identity": "chatgpt:fixture", "token": "fixture"}
        config = {"available": True, "model": "gpt-fixture", "reasoning_effort": "high"}
        old_history = [
            {
                "provider_calls_attempted": 2,
                "snapshot_sha256": "c" * 64,
                "model": "previous-model",
                "reset_at": "2026-10-29T00:00:00+00:00",
            }
        ]
        checkpoint = papers._new_work(
            old_snapshot_sha256,
            view.project.id,
            "d" * 64,
            "previous-model",
            "low",
            provider_calls_total=3,
            prior_runs=old_history,
        )
        checkpoint["provider_calls"] = 1
        checkpoint["next_batch"] = 1
        papers._save_work(str(path), checkpoint)

        async def fake_auth():
            return credential

        async def fake_configuration(**_kwargs):
            return config

        async def check() -> None:
            with (
                patch.object(papers, "auth_context", new=fake_auth),
                patch.object(papers, "configuration", new=fake_configuration),
                patch.object(papers, "_provider", side_effect=AssertionError("no inference")),
                patch.object(
                    papers,
                    "_provider_structured",
                    side_effect=AssertionError("no inference"),
                ),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://testserver",
                ) as client:
                    body = {
                        "path": str(path),
                        "expected_project_id": view.project.id,
                        "expected_binding": credential["identity"],
                        "expected_snapshot_sha256": stale_dialog_sha256,
                        "confirm_restart": True,
                        "long_form": True,
                    }
                    wrong_project = await client.post(
                        "/api/projects/papers/restart",
                        json={**body, "expected_project_id": "wrong-project"},
                    )
                    assert wrong_project.status_code != 200
                    unchanged = papers._load_work(str(path))
                    assert unchanged is not None
                    assert unchanged["provider_calls"] == 1

                    response = await client.post("/api/projects/papers/restart", json=body)
                    assert response.status_code == 200, response.text
                    result = response.json()
                    assert result["snapshot_sha256"] == current_snapshot_sha256
                    assert result["evidence_updated_since_preflight"] is True
                    assert result["provider_calls_previous_runs"] == 3
                    assert result["provider_calls_attempted"] == 0

                    assert papers._load_work(str(path)) is None
                    reset = papers._read_reset_ledger(str(path))
                    assert reset is not None
                    assert reset["snapshot_sha256"] == current_snapshot_sha256
                    assert reset["attempt_started"] is False
                    assert reset["provider_calls_total"] == 3
                    assert len(reset["prior_runs"]) == 2

                    repeated = await client.post("/api/projects/papers/restart", json=body)
                    assert repeated.status_code == 200, repeated.text
                    assert repeated.json()["provider_calls_previous_runs"] == 3
                    assert papers._load_work(str(path)) is None
                    reset_again = papers._read_reset_ledger(str(path))
                    assert reset_again is not None
                    assert len(reset_again["prior_runs"]) == 2
                    assert reset_again["provider_calls_total"] == 3
                    assert reset_again["snapshot_sha256"] == current_snapshot_sha256
                    assert papers.progress_status(str(path)) is None

                    preflight = papers.preflight(
                        str(path),
                        force_long_form=True,
                        expected_project_id=view.project.id,
                        expected_binding=credential["identity"],
                        mode=credential["mode"],
                        model=config["model"],
                        reasoning_effort=config["reasoning_effort"],
                    )
                    assert preflight["resume_available"] is False
                    assert preflight["checkpoint_exists"] is False
                    assert preflight["restart_ready"] is True
                    assert preflight["provider_calls_attempted"] == 0

        asyncio.run(check())


def test_explicit_restart_checkpoint_migrates_and_rebinds_safely() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "restart.sigma"
        view = initialize_project(
            path, "Restarted paper", "A saved evidence question", research_mode="mathematical"
        )
        current_snapshot = papers._snapshot(str(path))[1]
        prior_runs = [
            {
                "provider_calls_attempted": 5,
                "snapshot_sha256": "a" * 64,
                "model": "old-model",
                "reset_at": "2026-10-29T00:00:00+00:00",
            }
        ]
        checkpoint = papers._new_work(
            "b" * 64,
            view.project.id,
            "c" * 64,
            "old-model",
            "low",
            provider_calls_total=5,
            prior_runs=prior_runs,
        )
        checkpoint["explicit_restart_pending"] = True
        papers._save_work(str(path), checkpoint)
        loaded = papers._load_work(str(path))
        assert loaded is not None and loaded["explicit_restart_pending"] is True

        credential = {"identity": "fixture-credential", "mode": "api_key", "token": "unused"}
        config = {
            "available": True,
            "model": "gpt-fixture",
            "reasoning_effort": "high",
        }
        preview = papers.preflight(
            str(path),
            force_long_form=True,
            expected_project_id=view.project.id,
            expected_binding=credential["identity"],
            mode=credential["mode"],
            model=config["model"],
            reasoning_effort=config["reasoning_effort"],
        )
        assert preview["resume_available"] is True
        assert preview["provider_calls_attempted"] == 0
        assert preview["provider_calls_previous_runs"] == 5

        rebound: dict[str, Any] = {}
        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def fake_long_draft(_package, _binding, _config, state, _save_state, *args, **kwargs):
            rebound.update(state)
            return draft(f"project:{view.project.id}"), 0, 0

        async def current_credential():
            return credential

        async def current_configuration(*_args, **_kwargs):
            return config

        with (
            patch.object(papers, "auth_context", new=current_credential),
            patch.object(papers, "configuration", new=current_configuration),
            patch.object(papers, "_generate_long_draft", new=fake_long_draft),
            patch.object(papers, "_provider_structured", new=editorial_fixture.structured_provider),
            patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
            mock_pdf_inspection(),
        ):
            result = asyncio.run(
                papers.generate(
                    str(path),
                    credential["identity"],
                    view.project.id,
                    force_long_form=True,
                    expected_snapshot_sha256=current_snapshot,
                )
            )

        assert result["title"] == "An evidence-bound exploratory note"
        assert rebound["snapshot_sha256"] == current_snapshot
        assert rebound["model"] == config["model"]
        assert rebound["reasoning_effort"] == config["reasoning_effort"]
        assert rebound["provider_calls"] == 0
        published = papers.get_paper(str(path), result["paper_id"])
        editorial_calls = len(editorial_fixture.calls)
        assert editorial_calls == 0
        assert published["generation"]["editorial_attention"] == "none"
        assert published["generation"]["optional_stages"]["editorial_revision"] == "skipped"
        assert published["generation"]["editorial_provider_calls"] == editorial_calls
        assert published["generation"]["provider_calls_prior_runs"] == 5
        assert published["generation"]["provider_calls_lifetime_total"] == (
            5 + published["generation"]["provider_calls_attempted"]
        )
        assert rebound["prior_runs"] == prior_runs
        assert not rebound.get("explicit_restart_pending")
        assert papers._load_work(str(path)) is None


def test_frozen_v12_checkpoint_resume_and_explicit_authoring_restart() -> None:
    from sigma import editorial_guide

    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "historical-guide.sigma"
        view = initialize_project(path, "Historical guide", "Preserve old guidance")
        package, _ = papers._snapshot(str(path))
        old_bytes = Path("tests/fixtures/editorial_guide_v1.2.md").read_text(encoding="utf-8")
        old_guide = {
            "markdown": old_bytes,
            "version": "1.2",
            "sha256": hashlib.sha256(old_bytes.encode("utf-8")).hexdigest(),
        }
        assert editorial_guide.validate(old_guide) == old_guide
        package["editorial_guide"] = old_guide
        package, digest = papers._validate_frozen_snapshot(package, view.project.id)
        work = papers._new_work(digest, view.project.id, "a" * 64, "fixture-model", "low")
        work["frozen_package"] = package
        papers._save_work(str(path), work)

        resumed = papers._load_work(str(path))
        assert resumed is not None
        assert resumed["snapshot_sha256"] == digest
        assert resumed["frozen_package"]["editorial_guide"] == old_guide
        with patch.object(papers, "progress_status", return_value={"status": "paused"}):
            asyncio.run(
                papers.restart_unfinished_step(
                    str(path), view.project.id, digest, "review", request_id="b" * 32
                )
            )
            replay = asyncio.run(
                papers.restart_unfinished_step(
                    str(path), view.project.id, digest, "review", request_id="b" * 32
                )
            )
        assert replay["created"] is False
        restarted = papers._load_work(str(path))
        assert restarted is not None
        assert restarted["snapshot_sha256"] != digest
        assert restarted["frozen_package"]["editorial_guide"] == editorial_guide.frozen_snapshot()
        assert restarted["frozen_package"]["editorial_guide_source_snapshot_sha256"]
        assert restarted["prior_runs"][0]["snapshot_sha256"] == digest


def _legacy_document_checkpoint_save(original_save):
    """Model an old single-pass Document admission without changing production defaults."""

    def save(path, work):
        if work.get("editorial_attention") == "document" and not work.get("editorial_document"):
            work.pop("editorial_two_pass", None)
        return original_save(path, work)

    return save


@patch.object(
    papers.paper_editorial_revision.prose_policy,
    "ACTIVE_VERSION",
    papers.paper_editorial_revision.prose_policy.INCREMENTAL_VERSION,
)
def test_editorial_revision_dispatches_for_all_generation_modes() -> None:
    for long_form in (False, True):
        for auto_score in (False, True):
            with TemporaryDirectory() as temporary:
                path = Path(temporary) / "editorial-matrix.sigma"
                view = initialize_project(path, "Editorial matrix", "Inspect saved evidence")
                credential = {"identity": "fixture", "mode": "api_key", "token": "unused"}
                config = {"available": True, "model": "fixture-model", "reasoning_effort": "low"}
                fixture = EditorialFixture()
                authored = draft(f"project:{view.project.id}")

                async def author(*_args, _authored=authored, _config=config, **_kwargs):
                    return _authored, _config["model"]

                async def long_author(*_args, _authored=authored, **_kwargs):
                    return _authored, 0, 0

                async def current_auth(_credential=credential):
                    return _credential

                async def current_config(_config=config, **_kwargs):
                    return _config

                injection = {"pending": long_form and not auto_score}

                async def structured(
                    value,
                    account,
                    settings,
                    *,
                    schema_name,
                    response_model,
                    _fixture=fixture,
                    _injection=injection,
                    **kwargs,
                ):
                    response, model = await _fixture.structured_provider(
                        value,
                        account,
                        settings,
                        schema_name=schema_name,
                        response_model=response_model,
                        **kwargs,
                    )
                    if schema_name == "sigma_editorial_diagnosis" and _injection["pending"]:
                        _injection["pending"] = False
                        return response.model_copy(
                            update={"passages": response.passages[:-1]}
                        ), model
                    return response, model

                with (
                    patch.object(papers, "auth_context", new=current_auth),
                    patch.object(papers, "configuration", new=current_config),
                    patch.object(papers, "_provider", new=author),
                    patch.object(papers, "_generate_long_draft", new=long_author),
                    patch.object(
                        papers,
                        "_save_work",
                        new=_legacy_document_checkpoint_save(papers._save_work),
                    ),
                    patch.object(papers, "_provider_structured", new=structured),
                    patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                    mock_pdf_inspection(),
                ):
                    result = asyncio.run(
                        papers.generate(
                            str(path),
                            credential["identity"],
                            view.project.id,
                            force_long_form=long_form,
                            automatically_score_paper=auto_score,
                            editorial_attention="document",
                        )
                    )
                record = papers.get_paper(str(path), result["paper_id"])
                assert fixture.calls
                assert record["generation"]["editorial_stage_version"] == 1
                assert record["generation"]["editorial_provider_calls"] == len(fixture.calls)
                assert record["generation"]["automatically_score_paper"] is auto_score
                assert record["editorial_revision"]["status"] == "accepted"
                assert record["draft"] == record["editorial_revision"]["candidate"]
                if long_form and not auto_score:
                    assert "diagnosis-1-left" in record["editorial_revision"]["units"]
                    assert "diagnosis-1-right" in record["editorial_revision"]["units"]


@patch.object(
    papers.paper_editorial_revision.prose_policy,
    "ACTIVE_VERSION",
    papers.paper_editorial_revision.prose_policy.INCREMENTAL_VERSION,
)
def test_local_review_timeout_publishes_the_previously_verified_edits() -> None:
    from sigma import paper_editorial_revision as editorial

    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "local-editorial-timeout.sigma")
        view = initialize_project(Path(path), "Editorial timeout", "Inspect saved evidence")
        account = {"identity": "fixture", "mode": "api_key", "token": "unused"}
        config = {"available": True, "model": "fixture-model", "reasoning_effort": "low"}
        authored = draft(f"project:{view.project.id}")
        original = ["Consent is necessary.", "The evidence is incomplete."]
        authored.sections[0].paragraphs = original.copy()
        disclosures = [
            {
                "id": papers._editorial_disclosure_id(f"Boundary {index}"),
                "fact": f"Boundary {index}",
                "source_refs": [f"fixture:{ref}" for ref in range(70)],
            }
            for index in range(33)
        ]
        reviews = []
        groups = editorial._groups

        def split_reviews(rows, base, instructions, model, *args):
            if model is editorial.LocalParagraphReview:
                return [[row] for row in rows]
            return groups(rows, base, instructions, model, *args)

        async def structured(value, _binding, settings, *, schema_name, response_model, **_kwargs):
            if schema_name == "sigma_tex_proofread_patches":
                return response_model.model_validate({"corrections": []}), settings["model"]
            rows = value["rows"]
            if response_model is editorial.ProseAudit:
                return EditorialFixture().respond_packet(schema_name, value, response_model)
            if response_model is editorial.LocalProseEdits:
                return response_model(
                    edits=[
                        editorial.LocalProseEdit(
                            id=row["id"],
                            replacement="In this case, " + row["value"],
                        )
                        for row in rows
                        if row["value"] in original
                    ]
                ), settings["model"]
            assert response_model is editorial.LocalParagraphReview
            (row,) = rows
            reviews.append(original.index(row["value"]))
            if row["value"] == original[1]:
                await asyncio.Event().wait()
            return response_model(
                decisions=[editorial.LocalParagraphDecision(id=row["id"], outcome="approve")],
            ), settings["model"]

        with (
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=account)),
            patch.object(
                papers, "configuration", new=lambda **_kw: asyncio.sleep(0, result=config)
            ),
            patch.object(
                papers,
                "_provider",
                new=lambda *_a, **_kw: asyncio.sleep(0, result=(authored, config["model"])),
            ),
            patch.object(papers, "_provider_structured", new=structured),
            patch.object(editorial, "_groups", new=split_reviews),
            patch.object(papers, "_editorial_disclosure_facts", return_value=disclosures),
            patch.dict(editorial.LOCAL_CALL_LIMITS, {"sigma_editorial_localparagraphreview": 0.05}),
            patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
            mock_pdf_inspection(),
        ):
            result = asyncio.run(
                papers.generate(
                    path,
                    account["identity"],
                    view.project.id,
                    automatically_score_paper=False,
                    editorial_attention="local",
                )
            )
        record = papers.get_paper(path, result["paper_id"])
        assert reviews == [0, 1]
        assert record["draft"]["sections"][0]["paragraphs"] == [
            "In this case, " + original[0],
            original[1],
        ]
        assert record["draft"]["sections"][1]["paragraphs"] == authored.sections[1].paragraphs
        assert record["generation"]["optional_stages"]["editorial_revision"] == "complete"
        audit = record["editorial_revision"]["prose_audit"]
        assert audit["status"] == "clear"
        assert record["generation"]["editorial_provider_calls"] == 3 + len(audit["initial_units"])
        assert len(record["editorial_disclosures"]) == 32
        assert all(len(row["source_refs"]) == 64 for row in record["editorial_disclosures"])
        assert any(
            "bounded disclosure inventory" in issue
            for issue in record["generation"]["sigma_issues"]
        )
        assert record["editorial_revision"]["acceptance"]["children"] == ["local-assessment-1"]
        assert record["editorial_revision"]["units"]["local-assessment-2"]["attempts"] == [
            {"status": "unavailable", "usage": {}, "reason": "timeout"}
        ]
        assert any(
            "no usable provider review" in issue for issue in record["generation"]["sigma_issues"]
        )


@patch.object(
    papers.paper_editorial_revision.prose_policy,
    "ACTIVE_VERSION",
    papers.paper_editorial_revision.prose_policy.INCREMENTAL_VERSION,
)
def test_document_followup_preserves_accepted_local_publication() -> None:
    from sigma import paper_editorial_revision as editorial
    from sigma import paper_rewind

    for outcome in (
        "accepted",
        "expanded",
        "provider_error",
        "timeout",
        "budget",
        "skip",
        "resume",
    ):
        with TemporaryDirectory() as temporary:
            path = str(Path(temporary) / "document-followup.sigma")
            view = initialize_project(Path(path), "Document follow-up", "Keep evidence")
            account = {"identity": "fixture", "mode": "api_key", "token": "unused"}
            config = {"available": True, "model": "fixture-model", "reasoning_effort": "low"}
            fixture = EditorialFixture()
            started = asyncio.Event()
            calls: list[str] = []
            batch_progress = []
            prefix = "In practical terms, "

            async def capture_progress(event, _events=batch_progress):
                if event["stage"] == "editorial_revision" and event["total"] is not None:
                    _events.append((event["current"], event["total"], event["detail"]))

            async def author(*_args, _id=view.project.id, **_kwargs):
                return draft(f"project:{_id}"), "fixture-model"

            async def structured(
                value,
                binding,
                settings,
                *,
                schema_name,
                response_model,
                _outcome=outcome,
                _path=path,
                _started=started,
                _calls=calls,
                _fixture=fixture,
                _prefix=prefix,
                **kwargs,
            ):
                _calls.append(schema_name)
                if response_model is editorial.LocalProseEdits:
                    row = next(
                        row
                        for row in value["rows"]
                        if row["heading"]
                        not in {"Abstract", "Problem framing", "Methods", "Conclusions"}
                    )
                    return response_model(
                        edits=[
                            editorial.LocalProseEdit(
                                id=row["id"],
                                replacement=_prefix + row["value"],
                            )
                        ]
                    ), settings["model"]
                if response_model is editorial.LocalParagraphReview:
                    return response_model(
                        decisions=[
                            editorial.LocalParagraphDecision(id=row["id"], outcome="approve")
                            for row in value["rows"]
                        ]
                    ), settings["model"]
                if response_model is editorial.Diagnosis:
                    work = papers._load_work(_path)
                    assert work is not None
                    baseline = work["editorial_revision"]
                    assert baseline["status"] == "accepted"
                    assert work["editorial_document"]["original"] == baseline["candidate"]
                    if _outcome == "provider_error":
                        raise ProjectError("Document provider unavailable.")
                    if _outcome in {"timeout", "skip", "resume"} and not _started.is_set():
                        _started.set()
                        await asyncio.Future()
                if _outcome in {"accepted", "expanded"} and response_model is editorial.Revision:
                    (row,) = value["rows"]
                    return response_model(
                        edits=[
                            editorial.Patch(
                                id=row["id"],
                                expected_sha256=row["sha256"],
                                replacement="What the evidence establishes",
                                consolidated_into=None,
                                rationale="Describe the section's role in the argument.",
                            )
                        ]
                    ), settings["model"]
                response, model = await _fixture.structured_provider(
                    value,
                    binding,
                    settings,
                    schema_name=schema_name,
                    response_model=response_model,
                    **kwargs,
                )
                if _outcome in {"accepted", "expanded"} and response_model is editorial.Plan:
                    response = response.model_copy(
                        update={
                            "issues": [
                                editorial.Issue(
                                    targets=[_fixture.section_ids[0]],
                                    dependencies=[],
                                    purpose="Give the evidence section a more informative heading.",
                                    preserve="Keep every substantive claim and qualification.",
                                )
                            ]
                        }
                    )
                return response, model

            async def generate(
                _path=path,
                _id=view.project.id,
                _outcome=outcome,
                _started=started,
                _progress=capture_progress,
            ):
                def submit(**kwargs):
                    return papers.generate(
                        _path,
                        "fixture",
                        _id,
                        automatically_score_paper=False,
                        editorial_attention="document",
                        progress=_progress,
                        **kwargs,
                    )

                if _outcome not in {"skip", "resume"}:
                    return await submit()
                task = asyncio.create_task(submit())
                try:
                    await asyncio.wait_for(_started.wait(), timeout=5)
                    if _outcome == "skip":
                        papers.set_optional_stage_skip(
                            _path, "editorial_revision", skip=True, expected_run_id=None
                        )
                        return await task
                    assert await papers.cancel_generation(_path)
                    work = papers._load_work(_path)
                    assert work is not None
                    recovery = papers._recoverable_editorial_unit(work)
                    assert recovery == "diagnosis-1"
                    return await submit(authorized_editorial_recovery_unit=recovery)
                finally:
                    if not task.done():
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

            with (
                patch.object(
                    papers, "auth_context", new=lambda _a=account: asyncio.sleep(0, result=_a)
                ),
                patch.object(
                    papers,
                    "configuration",
                    new=lambda _c=config, **_kw: asyncio.sleep(0, result=_c),
                ),
                patch.object(papers, "_provider", new=author),
                patch.object(papers, "_provider_structured", new=structured),
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                patch.object(
                    editorial,
                    "DOCUMENT_FOLLOWUP_SECONDS",
                    0.05 if outcome == "timeout" else 180,
                ),
                patch.object(
                    editorial,
                    "MAX_DOCUMENT_FOLLOWUP_ATTEMPTS",
                    2 if outcome == "budget" else editorial.MAX_DOCUMENT_FOLLOWUP_ATTEMPTS,
                ),
                mock_pdf_inspection(),
            ):
                initial = original = None
                if outcome == "expanded":
                    initial = asyncio.run(
                        papers.generate(
                            path,
                            account["identity"],
                            view.project.id,
                            automatically_score_paper=False,
                            editorial_attention="none",
                        )
                    )
                    original = papers.get_paper(path, initial["paper_id"])
                    assert original["generation"]["editorial_attention"] == "none"
                    assert not any(name.startswith("sigma_editorial_") for name in calls)
                    calls.clear()
                    batch_progress.clear()
                    asyncio.run(
                        paper_rewind.create(
                            path,
                            initial["paper_id"],
                            view.project.id,
                            original["pdf_sha256"],
                            "writing",
                            auth=account,
                            config=config,
                        )
                    )
                    checkpoint = papers._load_work(path)
                    assert checkpoint is not None
                    assert checkpoint["editorial_attention"] == "none"
                result = asyncio.run(generate())
                if outcome == "expanded":
                    assert initial is not None and original is not None
                    assert papers.get_paper(path, initial["paper_id"]) == original
                    assert papers.get_pdf(path, initial["paper_id"]) == b"%PDF-fixture"
                    assert "sigma_editorial_diagnosis" in calls
            record = papers.get_paper(path, result["paper_id"])
            assert record["draft"]["sections"][0]["paragraphs"][0].startswith(prefix)
            assert record["generation"]["editorial_two_pass"] is True
            assert record["generation"]["editorial_provider_calls"] == sum(
                name.startswith("sigma_editorial_") for name in calls
            )
            assert calls.count("sigma_editorial_localproseedits") == 1
            assert batch_progress == [
                (0, 1, "Editing paragraphs"),
                (1, 1, "Editing paragraphs"),
                (1, 2, "Reviewing edits"),
                (2, 2, "Reviewing edits"),
            ]
            if outcome in {"accepted", "expanded"}:
                assert record["draft"]["sections"][0]["heading"] == "What the evidence establishes"
                assert record["editorial_document"]["candidate"] == record["draft"]
                assert record["editorial_revision"]["candidate"] != record["draft"]
            else:
                assert record["editorial_revision"]["candidate"] == record["draft"]
            if outcome in {"accepted", "expanded", "resume"}:
                assert record["editorial_document"]["status"] == "accepted"
            elif outcome == "skip":
                assert record["generation"]["optional_stages"]["editorial_revision"] == "skipped"
            elif outcome == "budget":
                assert (
                    record["editorial_document_diagnostic"] == "Editorial attempt budget exhausted."
                )
                assert record["generation"]["editorial_document_calls"] == 2
            else:
                assert record["editorial_document_diagnostic"] == (
                    "TimeoutError" if outcome == "timeout" else "ProjectError"
                )
            assert papers.get_pdf(path, result["paper_id"]) == b"%PDF-fixture"
            if outcome in {"accepted", "skip"}:
                asyncio.run(
                    paper_rewind.create(
                        path,
                        result["paper_id"],
                        view.project.id,
                        record["pdf_sha256"],
                        "validation",
                        auth=account,
                        config=config,
                    )
                )
                work = papers._load_work(path)
                assert work is not None and work["editorial_two_pass"] is True
                assert papers._editorial_accepted_draft(work).model_dump() == record["draft"]
                assert (
                    work["editorial_provider_calls"]
                    == record["generation"]["editorial_provider_calls"]
                )
                assert papers.get_pdf(path, result["paper_id"]) == b"%PDF-fixture"


@patch.object(
    papers.paper_editorial_revision.prose_policy,
    "ACTIVE_VERSION",
    papers.paper_editorial_revision.prose_policy.INCREMENTAL_VERSION,
)
def test_optional_paper_stages_publish_after_editorial_failure_and_active_skip() -> None:
    """Persist skip/undo, cancel a late proofreader and publish validated authored work."""
    from sigma import paper_editorial_revision, paper_scores

    for editorial_failure in ("ancestry", "provider", "saved ancestry", "local provider"):
        with TemporaryDirectory() as temporary:
            path = str(Path(temporary) / "optional-stages.sigma")
            view = initialize_project(Path(path), "Optional stages", "Keep evidence")
            identity = "fixture"
            account = {"identity": identity, "mode": "api_key", "token": "unused"}
            config = {"available": True, "model": "fixture-model", "reasoning_effort": "low"}
            proof_started = asyncio.Event()
            cancelled = asyncio.Event()
            score_started = asyncio.Event()
            score_cancelled = asyncio.Event()
            skip_active_score = editorial_failure in {"provider", "local provider"}
            seen: list[str] = []
            author_calls: list[str] = []
            fixture = EditorialFixture()

            async def author(*_args, _view=view, _config=config, _calls=author_calls, **_kwargs):
                _calls.append(_view.project.id)
                return draft(f"project:{_view.project.id}"), _config["model"]

            real_fits = paper_editorial_revision._fits

            def fits(payload, instructions, model, _failure=editorial_failure, _fits=real_fits):
                children = payload.get("children", [])
                if _failure in {"ancestry", "saved ancestry"} and (
                    model is paper_editorial_revision.Plan
                    or model is paper_editorial_revision.Summary
                    and len(children) > 1
                ):
                    return False
                return _fits(payload, instructions, model)

            async def provider(
                value,
                binding,
                settings,
                *,
                _started=proof_started,
                _cancelled=cancelled,
                _fixture=fixture,
                _failure=editorial_failure,
                **kwargs,
            ):
                if _failure == "provider" and kwargs["schema_name"] == "sigma_editorial_diagnosis":
                    raise ProjectError("Editorial provider temporarily unavailable.")
                if _failure == "local provider" and kwargs["schema_name"].startswith(
                    "sigma_editorial_"
                ):
                    raise ProjectError("Editorial provider temporarily unavailable.")
                if kwargs["schema_name"] == "sigma_tex_proofread_patches":
                    _started.set()
                    try:
                        await asyncio.Future()
                    except asyncio.CancelledError:
                        _cancelled.set()
                return await _fixture.structured_provider(value, binding, settings, **kwargs)

            async def observe(event, _seen=seen, _path=path, _active_score=skip_active_score):
                _seen.append(event["stage"])
                if (
                    not _active_score
                    and event["stage"] == "validation"
                    and event["state"] == "active"
                ):

                    def toggle(skip):
                        return papers.set_optional_stage_skip(
                            _path, "scoring", skip=skip, expected_run_id=event["run_id"]
                        )

                    assert toggle(True)["scoring"] == "pending"
                    pending = papers._load_work(_path)
                    assert pending is not None
                    assert pending["optional_stages"]["scoring"] == "pending"
                    assert "scoring" not in toggle(False)
                    undone = papers._load_work(_path)
                    assert undone is not None
                    assert "scoring" not in undone["optional_stages"]
                    assert toggle(True)["scoring"] == "pending"

            async def score(
                score_path,
                paper_id,
                *_args,
                _enabled=skip_active_score,
                _started=score_started,
                _cancelled=score_cancelled,
                **_kwargs,
            ):
                assert _enabled, "Score was skipped before dispatch"
                assert papers.get_pdf(score_path, paper_id) == b"%PDF-fixture"
                _started.set()
                try:
                    await asyncio.Future()
                finally:
                    _cancelled.set()

            async def run(
                _path=path,
                _view=view,
                _started=proof_started,
                _notice=observe,
                _identity=identity,
                _active_score=skip_active_score,
                _score_started=score_started,
                _editorial_failure=editorial_failure,
            ):
                generation = asyncio.create_task(
                    papers.generate(
                        _path,
                        _identity,
                        _view.project.id,
                        progress=_notice,
                        editorial_attention="local"
                        if _editorial_failure == "local provider"
                        else "document",
                    )
                )
                proof_wait = asyncio.create_task(_started.wait())
                try:
                    done, _ = await asyncio.wait(
                        {generation, proof_wait}, timeout=10, return_when=asyncio.FIRST_COMPLETED
                    )
                    if generation in done:
                        return await generation
                    assert proof_wait in done
                    papers.set_optional_stage_skip(
                        _path, "proofreading", skip=True, expected_run_id=None
                    )
                    if _active_score:
                        await asyncio.wait_for(_score_started.wait(), timeout=10)
                        papers.set_optional_stage_skip(
                            _path, "scoring", skip=True, expected_run_id=None
                        )
                    return await generation
                finally:
                    proof_wait.cancel()
                    if not generation.done():
                        generation.cancel()
                        await asyncio.gather(generation, return_exceptions=True)

            with (
                patch.object(
                    papers, "auth_context", new=lambda _a=account: asyncio.sleep(0, result=_a)
                ),
                patch.object(
                    papers,
                    "configuration",
                    new=lambda _c=config, **_kw: asyncio.sleep(0, result=_c),
                ),
                patch.object(papers, "_provider", new=author),
                patch.object(paper_editorial_revision, "_fits", new=fits),
                patch.object(
                    papers, "_save_work", new=_legacy_document_checkpoint_save(papers._save_work)
                ),
                patch.object(papers, "_provider_structured", new=provider),
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                patch.object(paper_scores, "score_paper", new=score),
                mock_pdf_inspection(),
            ):
                if editorial_failure == "saved ancestry":
                    real_revise = papers._revise_paper_manuscript

                    async def stop_before_fallback(*args, _revise=real_revise, **kwargs):
                        try:
                            return await _revise(*args, **kwargs)
                        except ProjectError as exc:
                            assert "cannot fit complete ancestry" in str(exc)
                            raise asyncio.CancelledError from exc

                    with patch.object(papers, "_revise_paper_manuscript", new=stop_before_fallback):
                        try:
                            asyncio.run(
                                papers.generate(
                                    path, identity, view.project.id, editorial_attention="document"
                                )
                            )
                        except asyncio.CancelledError:
                            pass
                        else:
                            raise AssertionError("Expected a stopped editorial checkpoint")
                    saved = papers._load_work(path)
                    assert saved is not None
                    assert saved["editorial_revision"]["status"] == "failed"
                result = asyncio.run(run())
            record = papers.get_paper(path, result["paper_id"])
            assert author_calls == [view.project.id]
            assert cancelled.is_set()
            assert "validation" in seen and "compile" in seen
            assert record["generation"]["optional_stages"] == {
                "editorial_revision": "failed"
                if editorial_failure == "local provider"
                else "skipped",
                "proofreading": "skipped",
                "scoring": "skipped",
            }
            assert "editorial_revision" not in record
            diagnostic = record["editorial_skip_diagnostic"]
            if editorial_failure in {"ancestry", "saved ancestry"}:
                assert "cannot fit complete ancestry" in diagnostic
                assert fixture.calls.count("sigma_editorial_summary") >= 2
            else:
                assert "temporarily unavailable" in diagnostic
            if editorial_failure == "local provider":
                assert record["generation"]["editorial_attention"] == "local"
                assert record["generation"]["editorial_provider_calls"] == 1
                listed = papers.list_papers(path)
                assert listed[0]["editorial_skip_diagnostic"] == diagnostic
            assert record["score"] is None
            assert "finishing" in seen and "complete" in seen
            assert score_cancelled.is_set() is skip_active_score
            assert record["generation"]["proofreading"]["provider_calls_attempted"] == 1


@patch.object(
    papers.paper_editorial_revision.prose_policy,
    "ACTIVE_VERSION",
    papers.paper_editorial_revision.prose_policy.INCREMENTAL_VERSION,
)
def test_failed_diagnosis_checkpoint_resumes_without_rewriting() -> None:
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "diagnosis-resume.sigma"
        view = initialize_project(path, "Editorial recovery", "Preserve the original draft")
        credential = {"identity": "fixture", "mode": "api_key", "token": "unused"}
        config = {"available": True, "model": "fixture-model", "reasoning_effort": "low"}
        fixture = EditorialFixture()
        authored = draft(f"project:{view.project.id}")
        author_calls = 0
        first_diagnosis = True
        stopped = False
        ordinary_save = _legacy_document_checkpoint_save(papers._save_work)

        async def author(*_args, **_kwargs):
            nonlocal author_calls
            author_calls += 1
            return authored, config["model"]

        async def structured(value, account, settings, *, schema_name, response_model, **kwargs):
            nonlocal first_diagnosis
            response, model = await fixture.structured_provider(
                value,
                account,
                settings,
                schema_name=schema_name,
                response_model=response_model,
                **kwargs,
            )
            if schema_name == "sigma_editorial_diagnosis" and first_diagnosis:
                first_diagnosis = False
                return response.model_copy(update={"passages": response.passages[:-1]}), model
            return response, model

        def save_then_interrupt(path_value, work):
            nonlocal stopped
            ordinary_save(path_value, work)
            checkpoint = work.get("editorial_revision") or {}
            root = checkpoint.get("units", {}).get("diagnosis-1", {})
            if not stopped and root.get("result") is not None:
                stopped = True
                raise asyncio.CancelledError

        with (
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)),
            patch.object(
                papers, "configuration", new=lambda **_kw: asyncio.sleep(0, result=config)
            ),
            patch.object(papers, "_provider", new=author),
            patch.object(papers, "_provider_structured", new=structured),
            patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
            mock_pdf_inspection(),
        ):
            with patch.object(papers, "_save_work", new=save_then_interrupt):
                try:
                    asyncio.run(
                        papers.generate(
                            str(path),
                            credential["identity"],
                            view.project.id,
                            automatically_score_paper=False,
                            editorial_attention="document",
                        )
                    )
                except asyncio.CancelledError:
                    pass
                else:
                    raise AssertionError("The completed bad diagnosis was not checkpointed")
            work = papers._load_work(str(path))
            assert work is not None
            assert author_calls == 1
            work["editorial_revision"]["status"] = "failed"
            work["editorial_revision"]["failure"] = (
                "Editorial diagnosis coverage is incomplete or duplicated."
            )
            ordinary_save(str(path), work)
            preview = papers.preflight(
                str(path),
                expected_project_id=view.project.id,
                expected_binding=credential["identity"],
                mode=credential["mode"],
                model=config["model"],
                reasoning_effort=config["reasoning_effort"],
            )
            assert preview["resume_available"] is True
            assert preview["editorial_recovery_unit"] is None
            assert preview["maximum_provider_calls"] > 0
            result = asyncio.run(
                papers.generate(
                    str(path),
                    credential["identity"],
                    view.project.id,
                    automatically_score_paper=False,
                )
            )
        record = papers.get_paper(str(path), result["paper_id"])
        assert author_calls == 1
        assert record["editorial_revision"]["status"] == "accepted"
        assert record["draft"] == record["editorial_revision"]["candidate"]
        assert record["generation"]["editorial_provider_calls"] == len(fixture.calls)


def test_evidence_envelope_budget_resumes_without_repacking() -> None:
    """A batch accepted during packing must be accepted before dispatch too.

    The batch_id field adds a few bytes beyond the 48 KB fields budget.
    Repacking would shift indices after a previously paid checkpoint, so
    preserve the original field groups and next_batch cursor.
    """
    source_ref = "project:fixture"
    fields = [
        {
            "field_ref": f"{i + 1:064x}",
            "source_ref": source_ref,
            "field": f"/data/value{i}",
            "value": "x" * 9_500 if i < 4 else "",
        }
        for i in range(5)
    ]
    batch = {"batch_id": "E2", "fields": fields}
    extra = 48_007 - len(papers._json(batch))
    assert 0 < extra < 12_000
    fields[-1]["value"] = "x" * extra
    assert len(papers._json(batch)) == 48_007
    assert len(papers._json({"fields": fields})) <= papers.MAX_PROVIDER_INPUT_BYTES
    limit = papers._evidence_input_limit(batch)
    assert limit > papers.MAX_PROVIDER_INPUT_BYTES
    assert 48_007 <= limit
    assert len(papers._provider_input_text(batch, "sigma_paper_evidence_batch", limit)) == 48_007

    first_batch = {
        "batch_id": "E1",
        "fields": [
            {
                "field_ref": "0" * 64,
                "source_ref": source_ref,
                "field": "/data/prior",
                "value": "already indexed",
            }
        ],
    }
    package = {
        "schema": "sigma-paper-evidence-v2",
        "project_id": "fixture",
        "sources": [{"id": source_ref, "kind": "project", "data": {"title": "Fixture"}}],
    }
    state = papers._new_work("a" * 64, "fixture", "b" * 64, "fixture-model", "high")
    state["next_batch"] = 1
    state["provider_calls"] = 1
    state["provider_calls_total"] = 1
    seen: list[str] = []

    async def fake_provider(
        input_value, _binding, _config, *, schema_name, max_input_bytes, **_kwargs
    ):
        seen.append(schema_name)
        if schema_name == "sigma_paper_evidence_batch":
            assert input_value is batch  # E1 is not replayed.
            assert max_input_bytes == limit
            return papers.EvidenceBatchResult(
                notes=[],
                conflicts_or_gaps=[],
                covered_field_refs=[field["field_ref"] for field in fields],
                omitted_fields=[],
            ), "fixture-model"
        raise ProjectError("fixture stop before paper planning")

    async def check() -> None:
        with (
            patch.object(papers, "_evidence_batches", return_value=[first_batch, batch]),
            patch.object(papers, "_provider_structured", new=fake_provider),
        ):
            try:
                await papers._generate_long_draft(
                    package,
                    {"identity": "fixture", "token": "fixture", "mode": "chatgpt"},
                    {"model": "fixture-model", "reasoning_effort": "high"},
                    state,
                    lambda _state: None,
                )
            except ProjectError as exc:
                assert "fixture stop before paper planning" in str(exc)
            else:
                raise AssertionError("Fixture must stop after completing E2")

    asyncio.run(check())
    assert seen[:2] == ["sigma_paper_evidence_batch", "sigma_long_paper_plan"]
    assert seen[2] == "sigma_long_paper_section"
    assert state["next_batch"] == 2
    assert state["provider_calls"] == 4  # E1 + E2 + failed plan + first section.
    assert state["plan"]  # Planning failure preserved a local source-linked outline.


def test_long_paper_outline_does_not_duplicate_large_evidence_reference_catalog() -> None:
    notes = [
        papers.EvidenceNote(
            statement=f"Saved evidence note {group:03d}",
            kind="result",
            evidence_refs=[f"{group * 12 + offset:064x}" for offset in range(12)],
        ).model_dump()
        for group in range(180)
    ]
    refs = sorted({reference for note in notes for reference in note["evidence_refs"]})
    plan_input = papers._long_plan_input(
        {"title": "Fixture", "investigation_type": "experimental", "difficulty": "hard"},
        notes,
        len(refs),
        len(notes),
    )
    # This bounded evidence index is valid by itself. The old plan shape copied
    # every 64-byte reference into a second list, pushing the input beyond 220 KB.
    assert len(papers._json(notes)) < papers.MAX_PLANNER_INDEX_BYTES
    legacy_input = {**plan_input, "indexed_source_ids": refs}
    assert len(papers._json(legacy_input)) > 220_000
    assert len(papers._json(plan_input)) <= 220_000
    assert "indexed_source_ids" not in plan_input
    assert {
        reference for note in plan_input["evidence_index"] for reference in note["evidence_refs"]
    } == set(refs)

    async def over_limit() -> None:
        with patch.object(
            papers.httpx,
            "AsyncClient",
            side_effect=AssertionError("oversized input must fail before dispatch"),
        ):
            try:
                await papers._provider_structured(
                    "input exceeds bound",
                    {"mode": "api_key", "token": "fixture"},
                    {"model": "fixture", "reasoning_effort": "high"},
                    instructions="fixture",
                    schema_name="sigma_long_paper_plan",
                    response_model=papers.LongPaperPlan,
                    max_input_bytes=4,
                )
            except ProjectError as exc:
                assert "Paper planning input is 21 bytes" in str(exc), str(exc)
                assert "4-byte bound" in str(exc)
            else:
                raise AssertionError("Oversized paper planning input must be rejected")

    async def rejects_before_counting_a_provider_call() -> None:
        project_id = "fixture-project"
        source_id = f"project:{project_id}"
        package = {
            "schema": "sigma-paper-evidence-v2",
            "project_id": project_id,
            "sources": [{"id": source_id, "kind": "project", "data": {"title": "Fixture"}}],
        }
        state = papers._new_work("a" * 64, project_id, "b" * 64, "fixture", "high")
        state.update(
            {
                "evidence_indexed": True,
                "evidence_notes": [
                    papers.EvidenceNote(
                        statement="A saved evidence note.", kind="result", evidence_refs=[source_id]
                    ).model_dump()
                ],
            }
        )

        async def section_only(input_value, _binding, _config, *, schema_name, **_kwargs):
            assert schema_name == "sigma_long_paper_section"
            return papers.LongSectionDraft(
                paragraphs=["The saved evidence requires additional verification."]
            ), "fixture"

        with (
            patch.object(papers, "_long_plan_input", return_value={"padding": "x" * 220_000}),
            patch.object(papers, "_provider_structured", new=section_only),
        ):
            generated, calls, _ = await papers._generate_long_draft(
                package,
                {"mode": "api_key", "identity": "fixture", "token": "unused"},
                {"model": "fixture", "reasoning_effort": "high"},
                state,
                lambda _state: None,
            )
        assert generated.sections
        assert state["plan"]  # Oversized planning input falls back locally.
        assert calls == len(generated.sections)  # No planning provider call was sent.

    asyncio.run(over_limit())
    asyncio.run(rejects_before_counting_a_provider_call())


def test_long_index_reduction_resumes_and_preserves_session_conflicts() -> None:
    async def check() -> None:
        project_id = "fixture-project"
        package = {
            "schema": "sigma-paper-evidence-v2",
            "project_id": project_id,
            "sources": [
                {"id": f"project:{project_id}", "kind": "project", "data": {"title": "Fixture"}},
                {
                    "id": "session:positive",
                    "kind": "session",
                    "data": {"finding": "Condition A showed regeneration after treatment."},
                },
                {
                    "id": "session:negative",
                    "kind": "session",
                    "data": {"finding": "Condition B showed no regeneration after treatment."},
                },
            ],
        }
        state = papers._new_work("a" * 64, project_id, "b" * 64, "gpt-fixture", "high")
        config = {"model": "gpt-fixture"}
        reductions = 0
        cancel_second_reduction = True
        stage_events: list[tuple[str, int | None, int | None, str]] = []
        batch_count = len(papers._evidence_batches(package))
        assert batch_count == 1

        async def fake_structured(input_value, _binding, _config, *, response_model, **kwargs):
            nonlocal reductions, cancel_second_reduction
            schema_name = kwargs.get("schema_name")
            if response_model is papers.EvidenceBatchResult:
                index = state["provider_calls_total"]
                kwargs["usage_sink"]["accepted_attempt"] = {
                    "provider": "vertex" if index % 2 else "openai",
                    "model": f"fixture-model-{index % 2}",
                    "effort": "high",
                    "attempt_id": f"attempt-{index}",
                }
                if schema_name == "sigma_paper_evidence_reduction":
                    reductions += 1
                    if reductions == 2 and cancel_second_reduction:
                        cancel_second_reduction = False
                        raise asyncio.CancelledError()
                    refs = list(
                        dict.fromkeys(ref for note in input_value for ref in note["evidence_refs"])
                    )
                    return (
                        papers.EvidenceBatchResult(
                            notes=[]
                            if "session:negative" in refs
                            else [
                                papers.EvidenceNote(
                                    statement=("Reduced while preserving source identities. " * 12)[
                                        :450
                                    ],
                                    kind="context",
                                    evidence_refs=refs[:12],
                                )
                            ],
                            conflicts_or_gaps=[],
                        ),
                        config["model"],
                    )
                fields = input_value["fields"]
                batch_refs = list(dict.fromkeys(field["source_ref"] for field in fields))
                refs = batch_refs[:3]
                return (
                    papers.EvidenceBatchResult(
                        notes=[
                            papers.EvidenceNote(
                                statement=(f"Distinct saved finding from {ref}. " * 10)[:450],
                                kind="negative" if ref.endswith("negative") else "result",
                                evidence_refs=[ref],
                            )
                            for ref in refs
                        ],
                        conflicts_or_gaps=(
                            [
                                papers.EvidenceConflict(
                                    statement="Separate sessions report positive regeneration and no regeneration under different recorded conditions.",
                                    evidence_refs=["session:positive", "session:negative"],
                                )
                            ]
                            if {"session:positive", "session:negative"}.issubset(batch_refs)
                            else []
                        ),
                        covered_field_refs=[field["field_ref"] for field in fields],
                    ),
                    config["model"],
                )
            if response_model is papers.LongPaperPlan:
                ref = f"project:{project_id}"
                base = draft(ref)
                return (
                    papers.LongPaperPlan(
                        title="Contrasting Session Evidence",
                        abstract=base.abstract,
                        abstract_claim_ids=["C1"],
                        problem_framing=base.problem_framing,
                        problem_framing_claim_ids=["C1"],
                        methods=base.methods,
                        methods_claim_ids=["C1"],
                        claims=base.claims,
                        sections=[
                            papers.LongSectionPlan(
                                heading="Positive session",
                                purpose="Describe the recorded positive finding and its context.",
                                evidence_refs=[ref],
                                claim_ids=["C1"],
                            ),
                            papers.LongSectionPlan(
                                heading="Negative session",
                                purpose="Describe the recorded negative finding and its context.",
                                evidence_refs=[ref],
                                claim_ids=["C1"],
                            ),
                        ],
                        limitations=base.limitations,
                        open_obligations=base.open_obligations,
                        conclusions=base.conclusions,
                        conclusion_claim_ids=["C1"],
                        validation_warnings=[],
                    ),
                    config["model"],
                )
            return papers.LongSectionDraft(
                paragraphs=["Source-linked section fixture prose."]
            ), config["model"]

        saved = []

        async def record_progress(
            stage: papers.PaperProgressStage,
            current: int | None,
            total: int | None,
            state: papers.PaperProgressState = "active",
            *,
            detail: str | None = None,
        ) -> None:
            del detail
            stage_events.append((stage, current, total, state))

        async def run():
            return await papers._generate_long_draft(
                package,
                {"mode": "chatgpt", "identity": "fixture", "token": "unused"},
                config,
                state,
                lambda current: saved.append(json.loads(papers._json(current))),
                record_progress,
            )

        with (
            patch.object(papers, "_provider_structured", new=fake_structured),
            patch.object(papers, "MAX_PLANNER_INDEX_BYTES", 1_000),
            patch.object(papers, "MAX_REDUCTION_GROUP_BYTES", 1_500),
        ):
            try:
                await run()
            except asyncio.CancelledError:
                pass
            else:
                raise AssertionError("The second reduction group should be interrupted")
            assert state["reduction_next_group"] == 1
            assert set(state["evidence_attempts"]) == {"1"}
            assert set(state["reduction_attempts"]) == {"2"}
            assert state["evidence_attempts"]["1"]["provider"] == "vertex"
            assert state["reduction_attempts"]["2"]["provider"] == "openai"
            extracted = [
                papers.EvidenceNote.model_validate(item) for item in state["reduction_input"]
            ]
            assert any(
                note.kind == "result" and note.evidence_refs == ["session:positive"]
                for note in extracted
            )
            assert any(
                note.kind == "negative" and note.evidence_refs == ["session:negative"]
                for note in extracted
            )
            reductions_before_resume = reductions
            draft_result, calls, _ = await run()
        assert reductions - reductions_before_resume == 1
        assert set(state["evidence_attempts"]) == {"1"}
        assert set(state["reduction_attempts"]) == {"2", "4"}
        assert state["reduction_attempts"]["4"]["attempt_id"] == "attempt-4"
        assert calls == state["provider_calls"]
        assert state["reduction_source_refs_omitted"] == ["session:negative"]
        assert state["reduction_note_compaction_events"] >= 1
        assert any("potential conflict" in item for item in draft_result.validation_warnings)
        assert any(
            "omitted notes covering 1 saved source" in item
            for item in draft_result.validation_warnings
        )
        assert len(draft_result.sections) == 2
        assert saved
        evidence = [item for item in stage_events if item[0] == "evidence"]
        assert evidence == [("evidence", 1, 1, "active"), ("evidence", 1, 1, "milestone")]
        sections = [item for item in stage_events if item[0] == "sections"]
        assert [item[1:3] for item in sections if item[3] == "active"] == [(0, 2), (1, 2)]
        assert any(item[0] == "planning" and item[3] == "active" for item in stage_events)
        assert any(item[0] == "consolidation" and item[3] == "active" for item in stage_events)
        assert all(item[0] != "index" for item in stage_events)

    asyncio.run(check())


def test_xenopus_sample_long_snapshot_uses_bounded_sections() -> None:
    sample_path = (
        Path(__file__).resolve().parents[1] / "samples/xenopus-tail-regeneration/project.json"
    )
    sample = json.loads(sample_path.read_text(encoding="utf-8"))
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "xenopus-v2.sigma"
        initialize_project(
            path, sample["title"] + " v2", sample["problem"], research_mode="mathematical"
        )
        project_view = inspect_project(path)
        base_export = {
            "project": {
                "id": project_view.project.id,
                "title": project_view.project.title,
                "problem": sample["problem"],
                "strategies": [],
            },
            "research_sessions": [],
            "agentic_runs": [
                {"run_id": "large-experiment", "steps": [{"step_id": "step-1", "output": ""}]}
            ],
        }
        base_export["research_sessions"] = [
            {
                "id": "session-positive",
                "status": "completed",
                "finding": "A trial group showed tail regeneration under the recorded condition.",
            },
            {
                "id": "session-negative",
                "status": "completed",
                "finding": "A separate trial group showed no tail regeneration under its recorded condition.",
            },
        ]
        with patch("sigma.api.export_project_view", return_value=base_export):
            empty_snapshot, _ = papers._snapshot(str(path))
        target_bytes = 483_485
        filler_size = target_bytes - len(papers._json(empty_snapshot))
        assert filler_size > 0
        base_export["agentic_runs"][0]["steps"][0]["output"] = "x" * filler_size
        with patch("sigma.api.export_project_view", return_value=base_export):
            snapshot, _ = papers._snapshot(str(path))
        assert len(papers._json(snapshot)) == target_bytes
        batch_count = len(papers._evidence_batches(snapshot))
        assert batch_count > 1
        with patch("sigma.api.export_project_view", return_value=base_export):
            preflight = papers.preflight(str(path))
        assert preflight["long_form"] is True
        assert preflight["snapshot_bytes"] == target_bytes
        assert preflight["evidence_batches"] == batch_count

        credential = {"identity": "chatgpt:fixture", "mode": "chatgpt", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
        }
        with (
            patch("sigma.api.export_project_view", return_value=base_export),
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)),
            patch.object(
                papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
            ),
            patch.object(
                papers,
                "_provider_structured",
                side_effect=AssertionError("preflight mismatch must stop before provider use"),
            ),
        ):
            try:
                asyncio.run(
                    papers.generate(
                        str(path),
                        credential["identity"],
                        project_view.project.id,
                        expected_snapshot_sha256="0" * 64,
                    )
                )
            except ProjectError as exc:
                assert "changed after paper preflight" in str(exc)
            else:
                raise AssertionError("Changed research must invalidate the preflight confirmation")
        provider_calls = 0
        batch_invocations: dict[str, int] = {}
        cancel_second_batch_once = True
        fail_first_section = True
        ref = f"project:{project_view.project.id}"

        async def fake_structured(input_value, _binding, _config, *, response_model, **_kwargs):
            nonlocal provider_calls, fail_first_section, cancel_second_batch_once
            provider_calls += 1
            if response_model is papers.EvidenceBatchResult:
                batch_id = input_value["batch_id"]
                batch_invocations[batch_id] = batch_invocations.get(batch_id, 0) + 1
                if input_value.get("batch_id") == "E2" and cancel_second_batch_once:
                    cancel_second_batch_once = False
                    raise asyncio.CancelledError()
                batch_refs = sorted({field["source_ref"] for field in input_value["fields"]})
                batch_fields = input_value["fields"]
                session_refs = [ref for ref in batch_refs if ref.startswith("session:")]
                return (
                    papers.EvidenceBatchResult(
                        notes=[
                            papers.EvidenceNote(
                                statement=f"The saved record in {source_ref} contains a distinct experimental finding.",
                                kind="context",
                                evidence_refs=[source_ref],
                            )
                            for source_ref in batch_refs[:3]
                        ],
                        conflicts_or_gaps=(
                            [
                                papers.EvidenceConflict(
                                    statement="Separate sessions report a positive regeneration finding and a negative no-regeneration finding; retain both conditions and source identities.",
                                    evidence_refs=session_refs[:2],
                                )
                            ]
                            if len(session_refs) > 1
                            else [],
                        )[0],
                        covered_field_refs=[field["field_ref"] for field in batch_fields[1:]],
                        omitted_fields=(
                            [
                                papers.OmittedEvidenceField(
                                    field_ref=batch_fields[0]["field_ref"],
                                    reason="The fixture marks one field as omitted for coverage-ledger regression.",
                                )
                            ]
                            if batch_fields
                            else []
                        ),
                    ),
                    config["model"],
                )
            if response_model is papers.LongPaperPlan:
                base = draft(ref)
                return (
                    papers.LongPaperPlan(
                        title="A Bounded Long-Form Xenopus Research Paper",
                        abstract=base.abstract,
                        abstract_claim_ids=["C1"],
                        problem_framing=base.problem_framing,
                        problem_framing_claim_ids=["C1"],
                        methods=base.methods,
                        methods_claim_ids=["C1"],
                        claims=base.claims,
                        sections=[
                            papers.LongSectionPlan(
                                heading="Evidence inventory",
                                purpose="Describe the saved source records and their scope.",
                                evidence_refs=[ref],
                                claim_ids=["C1"],
                            ),
                            papers.LongSectionPlan(
                                heading="Experimental interpretation",
                                purpose="Explain the supported interpretation and its limits.",
                                evidence_refs=[ref],
                                claim_ids=["C1"],
                            ),
                        ],
                        limitations=base.limitations,
                        open_obligations=base.open_obligations,
                        conclusions=base.conclusions,
                        conclusion_claim_ids=["C1"],
                        validation_warnings=[],
                    ),
                    config["model"],
                )
            if fail_first_section:
                fail_first_section = False
                raise ProjectError("fixture interruption after the outline was saved")
            return (
                papers.LongSectionDraft(
                    paragraphs=["The saved experimental record is discussed with its limitations."]
                ),
                config["model"],
            )

        with (
            patch("sigma.api.export_project_view", return_value=base_export),
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)),
            patch.object(
                papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
            ),
            patch.object(papers, "_provider_structured", new=fake_structured),
            patch.object(papers, "_compile_pdf", new=lambda _tex, **_kwargs: b"%PDF-fixture"),
            mock_pdf_inspection(),
        ):
            try:
                asyncio.run(papers.generate(str(path), credential["identity"]))
            except asyncio.CancelledError:
                pass
            else:
                raise AssertionError("The second evidence batch should be cancelled")
            partial_batch_checkpoint = papers._load_work(str(path))
            assert partial_batch_checkpoint is not None
            assert partial_batch_checkpoint["next_batch"] == 1
            completed_batch_calls = partial_batch_checkpoint["provider_calls"]
            try:
                asyncio.run(papers.generate(str(path), credential["identity"]))
            except ProjectError as exc:
                assert "fixture interruption" in str(exc)
            else:
                raise AssertionError("The fixture should interrupt after saving a section plan")
            checkpoint = papers._load_work(str(path))
            assert checkpoint is not None and checkpoint["plan"]
            assert checkpoint["next_batch"] == len(papers._evidence_batches(snapshot))
            assert batch_invocations["E1"] == 1
            assert batch_invocations["E2"] == 2
            assert papers.list_papers(str(path)) == []
            resume = papers.preflight(
                str(path),
                force_long_form=True,
                expected_project_id=project_view.project.id,
                expected_binding=credential["identity"],
                mode=credential["mode"],
                model=config["model"],
                reasoning_effort=config["reasoning_effort"],
            )
            assert resume["resume_available"] is True
            assert resume["completed_batches"] == batch_count
            assert resume["outline_complete"] is True
            assert resume["completed_sections"] == 0
            assert resume["provider_calls_attempted"] == checkpoint["provider_calls"]

            checkpoint["provider_calls"] = papers.MAX_LONG_PAPER_CALLS
            checkpoint["provider_calls_total"] = papers.MAX_LONG_PAPER_CALLS
            papers._save_work(str(path), checkpoint)
            exhausted_call_count = provider_calls
            try:
                asyncio.run(papers.generate(str(path), credential["identity"]))
            except ProjectError as exc:
                assert "bounded provider-call budget" in str(exc)
            else:
                raise AssertionError("An exhausted checkpoint must stop before another call")
            assert provider_calls == exhausted_call_count

            restarted = asyncio.run(
                papers.restart_work(
                    str(path),
                    project_view.project.id,
                    credential["identity"],
                    papers._snapshot(str(path))[1],
                    True,
                )
            )
            assert restarted["provider_calls_previous_runs"] == papers.MAX_LONG_PAPER_CALLS
            reset_preflight = papers.preflight(
                str(path),
                force_long_form=True,
                expected_project_id=project_view.project.id,
                expected_binding=credential["identity"],
                mode=credential["mode"],
                model=config["model"],
                reasoning_effort=config["reasoning_effort"],
            )
            assert reset_preflight["resume_available"] is False
            assert reset_preflight["checkpoint_exists"] is False
            assert reset_preflight["restart_ready"] is True
            assert reset_preflight["provider_calls_attempted"] == 0
            assert reset_preflight["provider_calls_previous_runs"] == papers.MAX_LONG_PAPER_CALLS
            calls_at_restart = provider_calls
            compile_attempts = 0

            def fail_compile_once(_tex, **_kwargs):
                nonlocal compile_attempts
                compile_attempts += 1
                if compile_attempts == 1:
                    raise RuntimeError("fixture TeX compilation failure")
                return b"%PDF-fixture"

            try:
                with (
                    patch.object(papers, "_compile_pdf", new=fail_compile_once),
                    mock_pdf_inspection(),
                ):
                    asyncio.run(papers.generate(str(path), credential["identity"]))
            except ProjectError as exc:
                assert "fixture TeX compilation failure" in str(exc)
            else:
                raise AssertionError("The injected TeX compilation failure must be reported")
            calls_after_compile_failure = provider_calls
            authored_checkpoint = papers._load_work(str(path))
            assert authored_checkpoint is not None
            assert len(authored_checkpoint["section_drafts"]) == 2

            try:
                with patch.object(
                    papers, "_save", side_effect=ProjectError("fixture publication failure")
                ):
                    asyncio.run(papers.generate(str(path), credential["identity"]))
            except ProjectError as exc:
                assert "fixture publication failure" in str(exc)
            else:
                raise AssertionError("The injected publication failure must be reported")
            assert provider_calls == calls_after_compile_failure
            assert papers._load_work(str(path)) is not None
            result = asyncio.run(papers.generate(str(path), credential["identity"]))

        saved = papers.get_paper(str(path), result["paper_id"])
        assert saved["snapshot_sha256"] == result["snapshot_sha256"]
        assert len(papers._json(saved["snapshot"])) == target_bytes
        assert saved["generation"]["long_form"] is True
        assert saved["generation"]["call_limit"] == (
            papers.MAX_LONG_PAPER_CALLS + papers.MAX_PROOFREAD_CALLS
        )
        assert saved["generation"]["provider_calls_attempted"] == provider_calls - calls_at_restart
        assert saved["generation"]["evidence_fields_omitted"] == batch_count
        assert len(saved["generation"]["omitted_evidence"]) == batch_count
        assert saved["generation"]["evidence_conflict_note_count"] >= 1
        assert any(
            conflict["evidence_refs"] == ["session:positive", "session:negative"]
            for conflict in saved["generation"]["evidence_conflicts"]
        )
        assert (
            saved["generation"]["provider_calls_lifetime_total"]
            == papers.MAX_LONG_PAPER_CALLS + provider_calls - calls_at_restart
        )
        assert saved["generation"]["provider_calls_prior_runs"] == papers.MAX_LONG_PAPER_CALLS
        assert saved["generation"]["omitted_evidence"][0]["field_ref"]
        assert saved["generation"]["omitted_evidence"][0]["reason"]
        assert saved["generation"]["material_evidence_omissions"]
        assert saved["draft"]["claims"][0]["status"] == "unresolved"
        assert saved["draft"]["abstract"].startswith("IMPORTANT EVIDENCE COVERAGE LIMITATION:")
        assert "exploratory record and its limitations" in saved["draft"]["abstract"]
        assert "provisional" in saved["draft"]["abstract"].casefold()
        assert "were not reviewed" in saved["draft"]["abstract"]
        assert len(saved["draft"]["abstract"]) <= 1600
        assert saved["draft"]["conclusions"][0].startswith("PROVISIONAL —")
        assert (
            "Only claims tied to the recorded snapshot are presented."
            in saved["draft"]["conclusions"][0]
        )
        assert any(
            "IMPORTANT EVIDENCE COVERAGE LIMITATION" in warning
            for warning in saved["author_review_warnings"]
        )
        assert any("potential conflict" in warning for warning in saved["author_review_warnings"])
        assert provider_calls > 3
        assert provider_calls - calls_at_restart > 2
        assert completed_batch_calls < checkpoint["provider_calls"]
        assert provider_calls == calls_after_compile_failure
        assert papers._load_work(str(path)) is None
        assert len(saved["draft"]["sections"]) == 2


def test_structured_fast_index_preserves_math_review_and_bounds_omissions() -> None:
    package, _plan = fast_package()
    notes, _ = papers._structured_evidence_index(package)
    note_text = "\n".join(note.statement for note in notes)
    note_kinds = {note.kind for note in notes}
    source_ids = {source["id"] for source in package["sources"]}
    assert all(note.evidence_refs and set(note.evidence_refs) <= source_ids for note in notes)
    for expected in (
        "empty arrangement has one region",
        "No independent proof checker was run.",
        "negative_findings/1: No effect.",
        "unresolved convexity obligation",
        "Prove every arrangement cell is convex",
        "computed_base_case_n0: 1",
    ):
        assert expected in note_text, expected
    assert {"negative", "question", "result"} <= note_kinds
    assert all(
        note.evidence_refs == ["session:onp-fixture"]
        for note in notes
        if "session:onp-fixture" in note.evidence_refs
    )

    original = papers._research_integrity_records(package)
    excerpts = papers._section_original_excerpts(
        original,
        {"session:onp-fixture"},
        "proof argument skeptic objection contradiction failure obligation results",
        60_000,
    )
    excerpt_text = "\n".join(item["content_excerpt"] for item in excerpts)
    for expected in (
        "For n=0 the empty arrangement has one region",
        "The source argues that separated pieces lie in different old cells",
        "No independent proof checker was run.",
        "investigator calls the argument complete",
        "Prove every arrangement cell is convex",
    ):
        assert expected in excerpt_text, expected
    unresolved = papers._reconcile_obligations(
        draft().model_copy(update={"open_obligations": []}), package
    )
    assert any(
        item["text"]
        == "Prove every arrangement cell is convex and every crossed cell splits into two cells."
        and item["status"] == "Not listed by author; not presumed resolved"
        for item in unresolved
    )
    rendered = papers._tex(
        draft(),
        [],
        "a" * 64,
        math_style=True,
        integrity_records=[
            {
                "source_ref": item["source_ref"],
                "field": item["field"],
                "content": {"excerpt": item["content_excerpt"], "truncated": item["truncated"]},
            }
            for item in excerpts
        ],
        integrity_excerpts=True,
        include_research_excerpts=True,
        include_validation_notes=True,
        obligation_reconciliation=unresolved,
    )
    assert r"\section{Issues found (diagnostic data)}" in rendered
    assert r"\section{Selected source-linked research excerpts}" in rendered
    assert "not presumed resolved" in rendered

    large_package, _ = fast_package()
    large_package["sources"][0]["data"] = {}
    large_package["sources"][1]["data"]["findings"] = [
        f"Finding {index}: " + ("This saved result is a limited observation. " * 8)
        for index in range(1_200)
    ]
    bounded, omitted = papers._structured_evidence_index(large_package)
    assert 0 < len(omitted) < 1_200
    assert len({item["field_ref"] for item in omitted}) == len(omitted)
    assert all(item["source_ref"] == "session:onp-fixture" for item in omitted)
    assert all(len(item["field_ref"]) == 64 and item["reason"] for item in omitted)
    assert len(papers._json([item.model_dump() for item in bounded])) <= papers.FAST_INDEX_MAX_BYTES
    assert any("No independent proof checker was run." in item.statement for item in bounded)


def test_original_passage_retrieval_exact_late_text_and_scope() -> None:
    from sigma import paper_passages

    late = "Convexity lemma: every intersection is connected, under the stated hypotheses."
    proof = ("Unrelated historical preamble. " * 500) + late + " Thus the induction follows."
    negative = "Counterexample: convexity fails without the stated hypotheses."
    records = [
        {"source_ref": "session:a", "field": "proof", "content": proof},
        {"source_ref": "session:b", "field": "negative_findings", "content": negative},
        {"source_ref": "session:c", "field": "conclusion", "content": "An unrelated record."},
    ]
    original = copy.deepcopy(records)
    index = paper_passages.PassageIndex(records, papers._json)
    rows = index.select({"session:a", "session:b"}, "convexity lemma hypotheses", 5_000)
    assert rows == index.select({"session:b", "session:a"}, "convexity lemma hypotheses", 5_000)
    assert len(papers._json(rows)) <= 5_000
    assert any(late in row["content_excerpt"] for row in rows)
    assert any(negative in row["content_excerpt"] for row in rows)
    for row in rows:
        record = next(record for record in records if record["source_ref"] == row["source_ref"])
        assert row["content_excerpt"] == record["content"][row["start_offset"] : row["end_offset"]]
        assert row["original_length"] == len(record["content"])
    assert records == original
    assert index.select({"missing"}, "convexity", 5_000) == []
    assert index.select({"session:c"}, "convexity", 5_000, require_relevance=True) == []
    tight = index.select({"session:a"}, "convexity lemma", 650)
    assert tight and len(papers._json(tight)) <= 650
    assert "convexity lemma" in tight[0]["content_excerpt"].casefold()
    package = {
        "sources": [
            {
                "id": ref,
                "data": {"excerpt": late, "status": "retrieved"},
                "source_material_scope": {"disposition": disposition},
            }
            for ref, disposition in (
                ("source:historical", "historical_only"),
                ("source:matching", "prior_read_matches_selection"),
                ("source:unread", "current_unread"),
            )
        ]
    }
    supplied = paper_passages.supplied_records(package)
    assert {row["source_ref"] for row in supplied} == {"source:historical", "source:matching"}
    scoped = paper_passages.PassageIndex(supplied, papers._json).select(
        {"source:historical", "source:matching", "source:unread"}, "convexity", 5_000
    )
    assert {row["source_material_disposition"] for row in scoped} == {
        "historical_only",
        "prior_read_matches_selection",
    }


def test_original_passage_short_math_query_and_argument_continuity() -> None:
    from itertools import pairwise

    from sigma import paper_passages

    method = "A preliminary method that does not establish the proposition. " * 1_500
    first = "RH: start with the exact assumptions. "
    bridge = "Intermediate step: the required estimate follows from the previous inequality. "
    proof = first + ("Auxiliary calculation. " * 165) + bridge
    proof += ("Carry the bound forward. " * 180) + "RH: conclusion under the assumptions. "
    proof += "Later repeated RH keyword. " * 400
    objection = "Counterexample: the estimate fails without the stated hypothesis."
    records = [
        {"source_ref": "session:proof", "field": "method", "content": method},
        {"source_ref": "session:proof", "field": "reasoning_steps", "content": proof},
        {"source_ref": "session:proof", "field": "negative_findings", "content": objection},
    ]
    index = paper_passages.PassageIndex(records, papers._json)
    rows = index.select({"session:proof"}, "RH", 15_000)
    assert rows == index.select({"session:proof"}, "RH", 15_000)
    assert len(papers._json(rows)) <= 15_000
    assert any(first in row["content_excerpt"] for row in rows)
    assert any(bridge in row["content_excerpt"] for row in rows)
    assert any(objection in row["content_excerpt"] for row in rows)
    proof_rows = [row for row in rows if row["field"] == "reasoning_steps"]
    assert proof_rows[0]["start_offset"] == 0
    assert all(left["end_offset"] >= right["start_offset"] for left, right in pairwise(proof_rows))
    for row in proof_rows:
        assert row["content_excerpt"] == proof[row["start_offset"] : row["end_offset"]]
    assert any(
        row["field"] == "reasoning_steps"
        for row in index.select({"session:proof"}, "unmatched-token", 5_000)
    )
    supplied = paper_passages.PassageIndex(
        [{"source_ref": "source:rh", "field": "excerpt", "content": method + first}], papers._json
    )
    assert any(
        first in row["content_excerpt"]
        for row in supplied.select({"source:rh"}, "RH", 1_000, require_relevance=True)
    )


def test_bounded_index_keeps_constructive_proof_amid_many_objections() -> None:
    """Large skeptical transcripts must not crowd proof evidence out of the paper."""
    package, _ = fast_package()
    package["sources"][1]["data"] = {
        "objections": [
            f"Objection {number}: " + "An unresolved counterexample requires review. " * 8
            for number in range(900)
        ],
        "proof": (
            "Construct a line arrangement with each new line meeting all earlier "
            "lines at distinct points; it contributes the maximum number of regions."
        ),
    }
    notes, omitted = papers._structured_evidence_index(package)
    assert omitted
    assert len(papers._json([note.model_dump() for note in notes])) <= papers.FAST_INDEX_MAX_BYTES
    assert any(note.kind == "question" for note in notes)
    assert any("Construct a line arrangement" in note.statement for note in notes)
    assert any("unresolved counterexample" in note.statement for note in notes)


def test_fast_planner_preview_bounds_input_and_preserves_source_coverage() -> None:
    """Large index previews stay bounded; section writers retain full research."""
    sources = [f"session:research-{index}" for index in range(1, 6)]
    notes = [
        papers.EvidenceNote(
            statement=(
                f"Source {source}, observation {number}: "
                + ("Evidence is incomplete; the alternative remains plausible. " * 5)
            ),
            kind=("negative" if number % 2 else "result"),
            evidence_refs=[source],
        )
        for number in range(90)
        for source in sources
    ]
    full_size = len(papers._json([note.model_dump() for note in notes]))
    preview, skipped = papers._fast_planner_preview(notes)
    assert full_size > papers.FAST_PLANNER_PREVIEW_BYTES
    assert len(papers._json(preview)) <= papers.FAST_PLANNER_PREVIEW_BYTES
    assert skipped > 0
    assert skipped + len(preview) == len(notes)
    assert {ref for item in preview for ref in item["evidence_refs"]} == set(sources)
    assert {item["kind"] for item in preview} == {"result", "negative"}
    assert len(notes) == 450
    # The preview must not mutate the last indexed research statement.
    assert notes[-1].statement == (
        f"Source {sources[-1]}, observation 89: "
        + ("Evidence is incomplete; the alternative remains plausible. " * 5)
    )


def test_long_paper_can_retrieve_sources_outside_planner_preview() -> None:
    """Preview size cannot remove a source from the full section-writing index."""
    package, plan = fast_package()
    for number in range(6):
        package["sources"].append(
            {
                "id": f"session:additional-{number}",
                "kind": "session",
                "data": {
                    "summary": (
                        f"Session {number} records an independent unresolved proof "
                        "obligation with a conflicting interpretation."
                    )
                },
            }
        )
    state = papers._new_work("a" * 64, "fast-fixture", "b" * 64, "fixture-model", "high")
    additional: list[str] = []
    sections_seen: list[list[dict[str, Any]]] = []

    async def provider(input_value, _binding, _config, *, schema_name, **_kwargs):
        if schema_name == "sigma_long_paper_plan":
            additional.extend(input_value["additional_indexed_source_refs"])
            assert input_value["outline_preview_skipped_notes"] > 0
            assert additional
            targeted_sections = list(plan.sections)
            targeted_sections[0] = targeted_sections[0].model_copy(
                update={"evidence_refs": [additional[0]]}
            )
            return plan.model_copy(update={"sections": targeted_sections}), "fixture-model"
        sections_seen.append(input_value["evidence_notes"])
        return papers.LongSectionDraft(
            paragraphs=["The evidence remains uncertain and source-linked."]
        ), "fixture-model"

    async def check() -> None:
        with (
            patch.object(papers, "FAST_PLANNER_PREVIEW_BYTES", 650),
            patch.object(papers, "_provider_structured", new=provider),
        ):
            output, calls, batches = await papers._generate_long_draft(
                package,
                {"mode": "api_key", "identity": "fixture", "token": "fixture"},
                {"model": "fixture-model", "reasoning_effort": "high"},
                state,
                lambda _state: None,
                structured_fast_path=True,
            )
        assert output.sections and calls == len(plan.sections) + 1 and batches == 0

    asyncio.run(check())
    assert state["evidence_strategy"] == "structured_v1"
    indexed_refs = {ref for note in state["evidence_notes"] for ref in note["evidence_refs"]}
    assert set(additional) <= indexed_refs
    assert all(sections_seen)
    assert any(additional[0] in note["evidence_refs"] for note in sections_seen[0])


def test_long_paper_retrieves_late_supplied_passage_outside_index() -> None:
    package, plan = fast_package()
    ref = "uploaded-pdf:exact-version"
    late = "The candidate proof depends on a convexity lemma; no evidence establishes the lemma."
    excerpt = "Historical material unrelated to this topic. " * 500 + late
    package["sources"].append(
        {
            "id": ref,
            "kind": "uploaded_pdf",
            "data": {"status": "retrieved", "excerpt": excerpt},
            "source_material_scope": {
                "disposition": "historical_only",
                "descriptor": {"title": "Archived source"},
            },
        }
    )
    state = papers._new_work("a" * 64, "fast-fixture", "b" * 64, "fixture-model", "high")
    original_index = papers._structured_evidence_index
    seen: list[int] = []

    def crowded_index(value):
        notes, omissions = original_index(value)
        # Model a source whose normalized notes were all crowded out of the
        # index. The frozen original record is still present and readable.
        return [note for note in notes if ref not in note.evidence_refs], omissions

    async def provider(input_value, _binding, _config, *, schema_name, **_kwargs):
        if schema_name == "sigma_long_paper_plan":
            assert any(
                row["source_ref"] == ref and late in row["content_excerpt"]
                for row in input_value["original_source_passages"]
            )
            claim = plan.claims[0].model_copy(
                update={
                    "evidence_refs": [*plan.claims[0].evidence_refs, ref],
                    "reasoning": "The candidate proof depends on an unverified convexity lemma.",
                }
            )
            return plan.model_copy(update={"claims": [claim]}), "fixture-model"
        rows = input_value["original_research_excerpts"]
        assert any(
            row["source_ref"] == ref
            and late in row["content_excerpt"]
            and row["source_material_disposition"] == "historical_only"
            and row["start_offset"] > 9_000
            for row in rows
        )
        assert len(papers._json(input_value)) <= 220_000
        seen.append(input_value["section_number"])
        return papers.LongSectionDraft(
            paragraphs=["The saved argument remains conditional on the unresolved lemma."]
        ), "fixture-model"

    async def check() -> None:
        with (
            patch.object(papers, "_structured_evidence_index", new=crowded_index),
            patch.object(papers, "_provider_structured", new=provider),
        ):
            output, calls, batches = await papers._generate_long_draft(
                package,
                {"mode": "api_key", "identity": "fixture", "token": "fixture"},
                {"model": "fixture-model", "reasoning_effort": "high"},
                state,
                lambda _state: None,
                structured_fast_path=True,
            )
        assert output.sections and calls == len(plan.sections) + 1 and batches == 0

    asyncio.run(check())
    assert sorted(seen) == list(range(1, len(plan.sections) + 1))
    assert package["sources"][-1]["data"]["excerpt"] == excerpt


def test_long_paper_retrieves_exact_optional_document_passages() -> None:
    package, plan = fast_package()
    late = "Candidate proof depends on the convexity lemma in the saved document."
    adverse = "Counterexample: the candidate proof fails without the convexity lemma."
    excerpt = "Unrelated archival background. " * 500 + late + "\\n" + adverse
    url = "https://example.org/optional-proof"
    data = {
        "id": "external:" + hashlib.sha256(url.encode()).hexdigest(),
        "url": url,
        "resolved_url": url,
        "status": "retrieved",
        "content_type": "text/plain",
        "content_sha256": hashlib.sha256(excerpt.encode()).hexdigest(),
        "excerpt_sha256": hashlib.sha256(excerpt.encode()).hexdigest(),
        "excerpt": excerpt,
    }
    ref = papers.paper_source_citations.saved_optional_ref(data)
    assert ref is not None
    valid = {"id": ref, "kind": "external_source", "data": data}
    package["sources"].extend(
        [
            valid,
            {**valid, "id": ref + ":wrong-version"},
            {**valid, "id": "tampered", "data": {**data, "excerpt": "Invented"}},
            {**valid, "id": "retracted", "data": {**data, "retracted": True}},
            {**valid, "id": "unread", "data": {**data, "status": "unavailable"}},
        ]
    )
    assert papers.paper_passages.optional_records(package) == [
        {
            "source_ref": ref,
            "field": "excerpt",
            "content": excerpt,
            "source_origin": "optional_external_evidence",
        }
    ]
    state = papers._new_work("a" * 64, "fast-fixture", "b" * 64, "fixture-model", "high")
    seen: list[int] = []

    def check_passages(rows):
        selected = [row for row in rows if row["source_ref"] == ref]
        assert selected
        assert any(late in row["content_excerpt"] for row in selected)
        assert any(adverse in row["content_excerpt"] for row in selected)
        for row in selected:
            assert row["source_origin"] == "optional_external_evidence"
            assert "source_material_disposition" not in row
            assert row["content_excerpt"] == excerpt[row["start_offset"] : row["end_offset"]]
        assert all(
            row["source_ref"] not in {ref + ":wrong-version", "tampered", "retracted", "unread"}
            for row in rows
        )

    async def provider(input_value, _binding, _config, *, schema_name, **_kwargs):
        if schema_name == "sigma_long_paper_plan":
            check_passages(input_value["original_source_passages"])
            claim = plan.claims[0].model_copy(
                update={
                    "evidence_refs": [*plan.claims[0].evidence_refs, ref],
                    "reasoning": "The saved document identifies a convexity dependency.",
                }
            )
            return plan.model_copy(update={"claims": [claim]}), "fixture-model"
        check_passages(input_value["original_research_excerpts"])
        assert len(papers._json(input_value)) <= 220_000
        seen.append(input_value["section_number"])
        return papers.LongSectionDraft(
            paragraphs=["The saved argument remains conditional on the convexity lemma."]
        ), "fixture-model"

    async def check() -> None:
        with patch.object(papers, "_provider_structured", new=provider):
            output, calls, batches = await papers._generate_long_draft(
                package,
                {"mode": "api_key", "identity": "fixture", "token": "fixture"},
                {"model": "fixture-model", "reasoning_effort": "high"},
                state,
                lambda _state: None,
                structured_fast_path=True,
            )
        assert calls == len(plan.sections) + 1 and batches == 0
        citations, bibliography = papers.paper_source_citations.resolve(
            output.model_dump(), package, []
        )
        assert {row["source_ref"] for row in citations} == {ref}
        assert len(bibliography) == 1
        tex = papers._tex(
            output, [], "a" * 64, reader_citations=citations, reader_bibliography=bibliography
        )
        assert r"\cite{" + bibliography[0]["key"] + "}" in tex
        assert url in tex

    asyncio.run(check())
    assert sorted(seen) == list(range(1, len(plan.sections) + 1))


def test_passage_aware_citations_preserve_paraphrases_and_scope() -> None:
    from sigma import paper_source_citations as citations

    statement = "The council approved emergency relief shipments subject to consent."
    paraphrase = "Emergency relief shipments received council approval subject to consent."
    decoy = "Cabinet directory lists the names of department secretaries."
    prior = "[PDF page 1]\nSIGMA AI-assisted research synthesis. " + statement
    prior += "\n[PDF page 2]\nNames of department secretaries."
    unused = "An unrelated fisheries assessment records seasonal population trends."
    table_only = "Recorded sample count: 12."
    low_overlap = "Authorization granted for aid deliveries."
    generic_quote = "Names of department secretaries."

    def saved_source(text: str, slug: str) -> dict[str, Any]:
        url = f"https://example.org/{slug}"
        digest = hashlib.sha256(text.encode()).hexdigest()
        data = {
            "id": "external:" + hashlib.sha256(url.encode()).hexdigest(),
            "url": url,
            "status": "retrieved",
            "excerpt": text,
            "content_sha256": digest,
            "excerpt_sha256": digest,
            "retrieved_at": "2026-05-14T10:00:00+00:00",
        }
        ref = citations.saved_optional_ref(data)
        assert ref is not None
        return {"id": ref, "kind": "external_source", "data": data}

    primary = saved_source(statement, "statement-on-emergency-relief")
    related = saved_source(paraphrase, "relief-shipments-statement")
    unrelated = saved_source(decoy, "cabinet-directory")
    historical = {
        "id": "uploaded-pdf:prior",
        "kind": "uploaded_pdf",
        "data": {
            **saved_source(prior, "prior")["data"],
            "filename": "prior_ONP_paper.pdf",
        },
        "source_material_scope": {"disposition": "historical_only"},
    }
    unused_source = saved_source(unused, "fisheries-assessment")
    table_source = saved_source(table_only, "sample-count")
    low_overlap_source = saved_source(low_overlap, "aid-deliveries")
    generic_source = saved_source(generic_quote, "department-directory")
    wrong_version = {**primary, "id": "wrong-version", "kind": "external_scholarly_source"}
    unread = {
        **historical,
        "id": "unread",
        "source_material_scope": {"disposition": "current_unread"},
    }
    tampered = {
        **primary,
        "id": "tampered",
        "data": {**primary["data"], "excerpt": "Fabricated text."},
    }
    sources = [
        primary,
        related,
        unrelated,
        historical,
        unused_source,
        table_source,
        low_overlap_source,
        generic_source,
        wrong_version,
        unread,
        tampered,
    ]
    package = {"sources": sources}
    manuscript = draft().model_dump()
    manuscript["claims"] = [
        {
            "id": "C1",
            "statement": statement,
            "status": "conditional",
            "evidence_refs": [
                source["id"] for source in sources if source not in (unused_source, table_source)
            ],
            "reasoning": (
                "The claim is conditional on consent; another document quotes "
                '"Names of department secretaries."'
            ),
        },
        {
            "id": "C2",
            "statement": unused,
            "status": "unresolved",
            "evidence_refs": [unused_source["id"]],
            "reasoning": "This is a separate claim, not discussed in the manuscript.",
        },
        {
            "id": "C3",
            "statement": table_only,
            "status": "established",
            "evidence_refs": [table_source["id"]],
            "reasoning": "The recorded count is only used in the comparison table.",
        },
    ]
    manuscript["abstract"] = statement + " The authorization remains conditional in this record."
    manuscript["abstract_claim_ids"] = ["C1"]
    manuscript["problem_framing_claim_ids"] = []
    manuscript["methods_claim_ids"] = []
    manuscript["conclusion_claim_ids"] = []
    manuscript["sections"] = [
        {
            "heading": "Comparison",
            "paragraphs": [paraphrase],
            "claim_ids": ["C1", "C2", "C3"],
            "tables": [
                {
                    "caption": "Table 1. Recorded sample count for comparison.",
                    "headers": ["Observation", "Count"],
                    "rows": [["Sample", "12"]],
                    "claim_ids": ["C3"],
                    "evidence_refs": [table_source["id"]],
                }
            ],
        }
    ]
    output = papers.PaperDraft.model_validate(manuscript)
    before = papers._json(package)
    rows, bibliography = citations.resolve(output.model_dump(), package, [], passage_aware=True)
    by_ref = {row["source_ref"]: row for row in rows}
    assert by_ref[primary["id"]]["passage_status"] == "exact_text"
    assert by_ref[related["id"]]["passage_status"] == "related_text"
    assert by_ref[unrelated["id"]]["passage_status"] == "unlocated"
    assert by_ref[low_overlap_source["id"]]["passage_status"] == "unlocated"
    assert by_ref[generic_source["id"]]["passage_status"] == "unlocated"
    assert by_ref[table_source["id"]]["passage_status"] == "exact_text"
    assert by_ref[historical["id"]]["quoted_pdf_pages"] == [1]
    assert (
        citations._passage({"statement": "Count: 12."}, "Count: 12.")["passage_status"]
        == "exact_text"
    )
    assert not {"wrong-version", "unread", "tampered"} & by_ref.keys()
    for source in (primary, related, historical, unused_source, table_source):
        row = by_ref[source["id"]]
        assert (
            row["passage_text"]
            == source["data"]["excerpt"][row["passage_start"] : row["passage_end"]]
        )
    by_key = {entry["key"]: entry for entry in bibliography}
    primary_key = by_ref[primary["id"]]["citation_key"]
    related_key = by_ref[related["id"]]["citation_key"]
    prior_key = by_ref[historical["id"]]["citation_key"]
    unused_key = by_ref[unused_source["id"]]["citation_key"]
    table_key = by_ref[table_source["id"]]["citation_key"]
    assert "statement on emergency relief" in by_key[primary_key]["label"]
    assert "retrieved 2026-05-14" in by_key[primary_key]["label"]
    assert "secondary context" in by_key[prior_key]["label"]
    assert "(historical version)" in by_key[prior_key]["label"]
    assert by_ref[unrelated["id"]]["citation_key"] not in by_key
    tex = papers._tex(
        output,
        [],
        "a" * 64,
        reader_citations=rows,
        reader_bibliography=bibliography,
        paper_render_revision=6,
    )
    assert r"\cite{" + primary_key + "}" in tex
    assert r"\cite{" + related_key + "}" in tex
    assert r"\bibitem{" + prior_key + "}" in tex
    assert r"\bibitem{" + unused_key + "}" not in tex
    assert r"\bibitem{" + table_key + "}" in tex
    assert r"\cite{" + table_key + "}" in tex
    without_table = output.model_copy(
        update={"sections": [output.sections[0].model_copy(update={"tables": []})]}
    )
    fallback_tex = papers._tex(
        without_table,
        [],
        "a" * 64,
        reader_citations=rows,
        reader_bibliography=bibliography,
        paper_render_revision=6,
    )
    assert r"\cite{" + table_key + "}" not in fallback_tex
    assert r"\bibitem{" + table_key + "}" not in fallback_tex
    removed_visual_tex = tex.replace(r"\cite{" + table_key + "}", "")
    pruned = citations.prune_unused_reader_bibliography(
        removed_visual_tex, {primary_key, related_key, prior_key, table_key}
    )
    assert r"\bibitem{" + table_key + "}" not in pruned
    assert r"\bibitem{" + primary_key + "}" in pruned
    assert r"\bibitem{" + prior_key + "}" in pruned
    assert "cabinet-directory" not in tex
    assert "support not independently verified" in tex
    assert "no located related passage" in tex
    assert papers._json(package) == before
    assert output.model_dump() == papers.PaperDraft.model_validate(manuscript).model_dump()
    old_rows, old_bibliography = citations.resolve(output.model_dump(), package, [])
    assert unrelated["id"] in {row["source_ref"] for row in old_rows}
    assert any(entry["label"] == "Saved external document" for entry in old_bibliography)


def test_reader_exact_document_attribution_and_mechanical_guard() -> None:
    from sigma import paper_source_citations as citations

    logical = "uploaded-pdf:12345678-1234-1234-1234-123456789abc"
    ref = logical + ":v:" + "a" * 64
    other = logical + ":v:" + "b" * 64
    excerpt = "[PDF page 7]\nA measured comparison yielded a conditional result."
    digest = hashlib.sha256(excerpt.encode()).hexdigest()
    data = {
        "filename": "Comparison report.pdf",
        "status": "retrieved",
        "excerpt": excerpt,
        "content_sha256": digest,
        "excerpt_sha256": digest,
        "incomplete_extract": True,
    }
    source = {
        "id": ref,
        "kind": "uploaded_pdf",
        "data": data,
        "source_material_scope": {"disposition": "prior_read_matches_selection"},
    }
    historical = {
        **source,
        "id": other,
        "data": {**data, "filename": "Previous report.pdf"},
        "source_material_scope": {"disposition": "historical_only"},
    }
    unread = {
        **source,
        "id": logical,
        "source_material_scope": {"disposition": "current_unread"},
    }
    package = {"sources": [source, historical, unread]}
    original = papers._json(package)
    labels = citations.reader_reference_labels(package)
    assert labels == {
        ref: "Comparison report.pdf (partial extract)",
        other: "Previous report.pdf (historical version) (partial extract)",
    }
    assert citations.project_exact_refs(f"[{ref}]", labels) == "[" + labels[ref] + "]"
    assert citations.project_exact_refs(ref + ":wrong", labels) == ref + ":wrong"
    assert citations.project_exact_refs(logical, labels) == logical
    assert citations.project_exact_refs("prefix-" + ref, labels) == "prefix-" + ref
    output = draft(ref)
    statement = "A measured comparison yielded a conditional result."
    output.claims[0].statement = statement
    output.claims[0].reasoning = 'The report states "' + statement + '"'
    output.sections[0].paragraphs = [statement + f" [{ref}]"]
    rows, legacy = citations.resolve(output.model_dump(), package, [], passage_aware=True)
    revised_rows, bibliography = citations.resolve(
        output.model_dump(), package, [], passage_aware=True, conventional=True
    )
    assert revised_rows == rows
    assert rows[0]["quoted_pdf_pages"] == [7]
    assert bibliography[0]["key"] == legacy[0]["key"]
    assert bibliography[0]["label"] == "Comparison report.pdf"
    audit_labels = {
        item["source_ref"]: item["label"] for item in papers._source_reference_records(package)
    }
    old = papers._tex(
        output,
        [],
        "a" * 64,
        source_reference_map=audit_labels,
        reader_citations=rows,
        reader_bibliography=legacy,
        paper_render_revision=13,
    )
    current = papers._tex(
        output,
        [],
        "a" * 64,
        source_reference_map=audit_labels,
        reader_reference_map=labels,
        reader_citations=rows,
        reader_bibliography=bibliography,
        paper_render_revision=14,
    )
    assert "prior read matching selection" in old
    assert "prior read matching selection" not in current
    assert "[Comparison report.pdf (partial extract)]" in current
    assert "[[Comparison report.pdf (partial extract)]]" not in current
    assert "Document version" not in current
    assert "Cited extract is partial." in current
    assert papers._json(package) == original
    if shutil.which("tectonic"):
        pdf = pypdfium2.PdfDocument(papers._compile_pdf(current, timeout_seconds=90))
        try:
            extracted = " ".join(
                " ".join(page.get_textpage().get_text_range().split()) for page in pdf
            )
            assert "Comparison report.pdf" in extracted
            assert "prior read matching selection" not in extracted
        finally:
            pdf.close()

    grouped = r"$x^{a+b}$"
    changed = r"$x^a+b$"
    assert papers._tex_semantic_signature(grouped) == papers._tex_semantic_signature(changed)
    strict = papers._tex_semantic_signature(grouped, strict_grouping=True)
    assert strict != papers._tex_semantic_signature(changed, strict_grouping=True)
    assert strict == papers._tex_semantic_signature(r"\[x^{a+b}\]", strict_grouping=True)
    cite = papers._tex_semantic_signature(r"\cite[p. 7]{report}", strict_grouping=True)
    assert cite != papers._tex_semantic_signature(r"\cite[p. 8]{report}", strict_grouping=True)
    layout = papers._tex_semantic_signature(
        r"\emergencystretch=2em " + grouped, strict_grouping=True
    )
    assert layout == papers._tex_semantic_signature(
        r"\emergencystretch=3em " + grouped, strict_grouping=True
    )


def test_reader_disclosure_projection_requires_assessed_exact_fact() -> None:
    output = draft()
    fact = papers._MATERIAL_OMISSION_DISCLOSURE
    disclosures = [{"id": papers._editorial_disclosure_id(fact), "fact": fact, "source_refs": []}]
    boundary = "The comparison remains conditional on independent measurements."
    boundary_id = papers._editorial_disclosure_id(boundary)
    disclosures.append({"id": boundary_id, "fact": boundary, "source_refs": []})
    output.limitations = ["Independent measurements are still required for this comparison."]

    def render(revision: int, covered: set[str]) -> str:
        return papers._tex(
            output,
            [],
            "a" * 64,
            editorial_revision=True,
            material_omissions=[{"source_ref": "fixture", "reason": "bounded selection"}],
            publication_boundaries=[boundary],
            editorial_disclosures=disclosures,
            editorial_covered_ids=covered,
            paper_render_revision=revision,
        )

    all_ids = {row["id"] for row in disclosures}
    legacy = render(13, all_ids)
    missing = render(14, set())
    assessed = render(14, all_ids)
    assert fact in legacy and fact in missing and fact not in assessed
    assert boundary in legacy and boundary in missing and boundary not in assessed
    assert output.limitations[0] in assessed
    assert boundary in render(14, {disclosures[0]["id"]})
    assert fact in render(14, {boundary_id})

    retained = papers._tex(
        output,
        [],
        "a" * 64,
        editorial_revision=True,
        material_omissions=[{"source_ref": "fixture", "reason": "bounded selection"}],
        publication_boundaries=[],
        editorial_disclosures=disclosures,
        editorial_disclosures_to_render=all_ids,
        paper_render_revision=14,
    )
    assert retained.count(fact) == 1
    assert retained.count(boundary) == 1

    omissions = [{"source_ref": "fixture", "reason": "bounded selection"}]
    with (
        patch.object(papers, "_research_boundary_candidates", return_value=([], [], 0)),
        patch.object(papers, "_publication_boundaries_for_render", return_value=[boundary]),
    ):
        derived = papers._editorial_disclosure_facts(output, {}, omissions, math_style=False)
    assert derived == [
        disclosures[1],
        {**disclosures[0], "source_refs": ["fixture"]},
    ]


def test_research_type_specific_tex_sections_and_authoring_guidance() -> None:
    expected = {
        "biology": ("Introduction and biological context", "cross-species limits"),
        "mathematical": ("Introduction", "bridges between logical steps"),
        "military": ("Question and operational context", "alternative courses of action"),
    }
    for research_type, (heading, guidance) in expected.items():
        tex = papers._tex(draft(), [], "f" * 64, investigation_type=research_type)
        assert rf"\section{{{heading}}}" in tex
        # Writing instructions guide generation; they must not leak into the
        # reader-facing paper as a boilerplate paragraph.
        assert guidance in papers._paper_style(research_type)[3]
        assert guidance not in tex
    math_tex = papers._tex(draft(), [], "f" * 64, math_style=True, include_claim_details=True)
    assert r"\section{Introduction}" in math_tex
    assert r"\section{Claim and source notes}" in math_tex


def test_writing_source_selection_reuses_complete_prior_set_and_skips_failures() -> None:
    """Only resolved Project Types publication links may reach the paper writer."""
    from sigma import paper_writing_sources, project_types

    # Reference usage is user-scoped. This multi-source fixture must not
    # inherit the logged-in developer's enabled/disabled reference switches
    # or their private additions to the curated catalog.
    with (
        patch.object(project_types, "reference_preferences", return_value={}),
        patch.object(
            project_types,
            "common_custom_references",
            return_value={field: [] for field in project_types.REFERENCE_FIELDS},
        ),
        patch.object(project_types, "builtin_custom_references", return_value={}),
    ):
        common = project_types.common_references()["publication_standards_references"]
        resolved = project_types.get_type("mathematical")
    assert resolved is not None
    catalog = list(resolved.publication_standards_references)
    common_urls = {item["url"] for item in common}
    math_only = {item["url"] for item in catalog} - common_urls
    assert math_only
    # Keep this selection fixture at the three-document acquisition bound as
    # the operator-curated common catalog grows independently of this test.
    official = [item for item in catalog if item["url"] in math_only][:1] + common[:2]
    assert len(official) == 3
    project = {
        "investigation_type": "mathematical",
        "title": "Nonconsecutive Subset Sums Modulo 3",
        "publication_references": official,
        "research_standards_references": [
            {
                "name": "Research should not be read as publication guidance",
                "url": "https://example.org/research-only",
            }
        ],
    }
    calls: list[str] = []

    async def fetch(url: str) -> str | None:
        calls.append(url)
        return "Readable, relevant scientific writing guidance. " * 20

    async def unavailable(_url: str) -> None:
        raise RuntimeError("unavailable writing source")

    async def check() -> None:
        chosen, status = await paper_writing_sources.select(project, fetch=fetch)
        assert status == "selected" and len(chosen) == 3
        assert {item["url"] for item in chosen} == {item["url"] for item in official}
        assert chosen[0]["url"] in math_only
        assert "https://example.org/research-only" not in calls
        assert all(len(item["excerpt"]) >= 450 for item in chosen)
        assert all(item["type"] == "mathematical" for item in chosen)

        count = len(calls)
        reused, mode = await paper_writing_sources.select(project, chosen, fetch=fetch)
        assert mode == "reused" and reused == chosen and len(calls) == count

        tampered = [dict(item) for item in chosen]
        tampered[0]["sha256"] = "0" * 64
        updated, mode = await paper_writing_sources.select(project, tampered, fetch=fetch)
        assert mode == "selected" and updated == chosen

        changed = {
            **project,
            "publication_references": [
                *official,
                {"name": "New official journal", "url": "https://example.org/new-official-methods"},
            ],
        }
        count = len(calls)
        refreshed, mode = await paper_writing_sources.select(changed, chosen, fetch=fetch)
        assert mode == "selected" and len(calls) > count
        assert refreshed[0]["reference_set_sha256"] != chosen[0]["reference_set_sha256"]

        no_config, mode = await paper_writing_sources.select(
            {
                "investigation_type": "mathematical",
                "title": "No official references",
                "research_standards_references": official,
            },
            fetch=fetch,
        )
        assert mode == "unavailable" and no_config == []

        unavailable_items, mode = await paper_writing_sources.select(project, fetch=unavailable)
        assert mode == "unavailable" and unavailable_items == []

        # One inaccessible document cannot block valid writing guidance.
        async def partial_fetch(url: str) -> str | None:
            return None if url == official[0]["url"] else "Valid editorial guidance. " * 35

        partial, mode = await paper_writing_sources.select(project, fetch=partial_fetch)
        assert mode == "selected" and len(partial) == 2
        unchanged, mode = await paper_writing_sources.select(project, partial, fetch=unavailable)
        assert mode == "reused" and unchanged == partial

    asyncio.run(check())

    # The old catalog is absent, and explicit unsafe URLs are never contacted.
    assert not hasattr(paper_writing_sources, "CATALOG")
    for bad in (
        "http://127.0.0.1/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/internal",
        "http://user:password@example.org/private",
        "http://example.org:8080/admin",
        "file:///etc/passwd",
        "https://example.org:abc/path",
        "https://example.org/path\nx",
    ):
        assert not paper_writing_sources._valid_public_url(bad)
    assert paper_writing_sources._valid_public_url("https://example.org/guide.pdf")


def test_literature_paper_prompts_are_literary_and_preserve_citations() -> None:
    """Both the long-form and single-shot writers use the built-in style/method lens."""
    heading, method_heading, result_heading, style = papers._paper_style("literature")
    assert heading == "Introduction and literary context"
    assert method_heading == "Interpretive approach and sources"
    assert result_heading == "Close readings and interpretations"
    assert "source-grounded literary interpretation" in style
    instructions = papers._subject_methodology("literature")
    assert "literary-critical essay, not a proof" in instructions
    assert "Quote a literary passage only when its actual words are present" in instructions
    assert "structured\nclaim IDs, evidence references" in instructions
    assert "External scholarship is citable only when actually" in instructions
    assert "Interpretive exploration is welcome" in instructions
    assert "Make important conjectural leaps visible in natural prose" in instructions
    assert 'repeatedly write "speculation" or "speculative"' in instructions
    assert "Never present\nimagined authorial intentions" in instructions
    assert "qualified, text-grounded" in style
    assert papers._subject_methodology("mathematical") == papers.MATHEMATICS_INSTRUCTIONS
    assert papers._subject_methodology("physics") == papers.PHYSICS_INSTRUCTIONS
    assert papers._subject_methodology("default") == ""


def _run_publication_checkpoint_recovery_scenario(
    interrupt_at: str,
    legacy_revision: int = 1,
    *,
    auto_score: bool = True,
    explicit_pdf_restart: bool = False,
    bad_hash: bool = False,
) -> None:
    """Stop/Play must never repeat paid authoring or completed PDF work."""
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / ("resume-" + interrupt_at + ".sigma")
        view = initialize_project(
            path, "Resumable publication", "Retain the exact published paper."
        )
        credential = {"identity": "fixture:resume", "mode": "api_key", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "gpt-6.1-sol",
            "reasoning_effort": "high",
        }
        author_calls = 0
        proofreading_calls = 0
        audit_identifier = "1234567890abcdef" * 4
        compile_calls = 0
        score_calls = 0
        resumed_events: list[papers.PaperProgressEvent] = []
        score_case = interrupt_at != "pdf"

        async def author(package, *_args):
            nonlocal author_calls
            author_calls += 1
            assert package["editorial_guide"] == papers.editorial_guide.frozen_snapshot()
            source = next(item["id"] for item in package["sources"] if item["kind"] == "project")
            authored = draft(source)
            if interrupt_at == "pdf":
                authored = authored.model_copy(
                    update={"limitations": ["Recorded request identifier: " + audit_identifier]}
                )
            return authored, config["model"]

        editorial_fixture = EditorialFixture()

        async def proofreader(value, _binding, _config, *, response_model, **kwargs):
            nonlocal proofreading_calls
            editorial = editorial_fixture.respond(value, response_model=response_model, **kwargs)
            if editorial is not None:
                return editorial
            proofreading_calls += 1
            return response_model(corrections=[]), config["model"]

        def compile_pdf(_tex: str, *, diagnostics: list[str], **_kwargs) -> bytes:
            nonlocal compile_calls
            compile_calls += 1
            if interrupt_at == "pdf":
                # The first compile verifies TeX for proofreading.
                # Calls 2 and 3 are PDF passes 1 and 2, respectively.
                if compile_calls == 2:
                    diagnostics.append("Overfull \\hbox (10.0pt too wide)")
                if compile_calls == 3:
                    raise asyncio.CancelledError()
            return b"%PDF-fixture"

        async def score(path_value, paper_id, *_args, **_kwargs):
            from sigma import paper_scores

            nonlocal score_calls
            score_calls += 1
            if score_case and score_calls == 1:
                raise asyncio.CancelledError()
            record = papers.get_paper(path_value, paper_id, include_tex=False)
            judgment = paper_scores.PaperJudgment.model_validate(
                {
                    category: {"earned": 80, "explanation": "Fixture scoring."}
                    for category in paper_scores.WEIGHTS
                }
            )
            return paper_scores._save_score(
                path_value, paper_id, paper_scores._make_score(judgment, record["pdf_sha256"])
            )

        async def collect(event: papers.PaperProgressEvent) -> None:
            resumed_events.append(event)

        with (
            patch("sigma.report_fonts.require_fonts", return_value=()),
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)),
            patch.object(
                papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
            ),
            patch.object(papers, "_provider", new=author),
            patch.object(papers, "_provider_structured", new=proofreader),
            patch.object(papers, "_compile_pdf", new=compile_pdf),
            patch.object(
                papers,
                "_repair_tex_layout",
                new=lambda tex, _warnings: (tex + "\\n% corrected layout", "bounded layout repair"),
            ),
            patch.object(
                papers.paper_writing_sources,
                "select",
                new=lambda *_args, **_kwargs: asyncio.sleep(0, result=([], "unavailable")),
            ),
            patch("sigma.paper_scores.score_paper", new=score),
            mock_pdf_inspection(),
        ):
            try:
                if interrupt_at == "pdf":
                    with patch.object(
                        papers, "_paper_render_revision", return_value=legacy_revision
                    ):
                        asyncio.run(
                            papers.generate(
                                str(path),
                                credential["identity"],
                                view.project.id,
                                automatically_score_paper=auto_score,
                                publication_style="report" if explicit_pdf_restart else "academic",
                            )
                        )
                else:
                    asyncio.run(papers.generate(str(path), credential["identity"], view.project.id))
            except asyncio.CancelledError:
                pass
            else:
                raise AssertionError(
                    "The injected stop must interrupt the selected publication step"
                )
            checkpoint = papers._load_work(str(path))
            assert checkpoint is not None
            assert checkpoint.get("validated_draft") is not None
            assert checkpoint.get("proofread_ready") is not None
            assert checkpoint["automatically_score_paper"] is auto_score
            if score_case:
                assert checkpoint.get("published_paper_id")
                assert len(papers.list_papers(str(path))) == 1
                assert checkpoint["progress"]["stage"] == "scoring"
                if interrupt_at == "legacy_score":
                    # Simulate the old behavior: PDF and scoring sidecar
                    # survive, but checkpoint.json was discarded.
                    status = papers._read_progress_status(str(path))
                    assert status is not None
                    papers._write_progress_status(
                        str(path), {**status, "paper_id": checkpoint["published_paper_id"]}
                    )
                    papers._work_file(str(path), create=False).unlink()
                    legacy = papers.preflight(
                        str(path),
                        expected_binding=credential["identity"],
                        mode="api_key",
                        model=config["model"],
                        reasoning_effort=config["reasoning_effort"],
                    )
                    assert legacy["resume_available"]
                    assert legacy["checkpoint_exists"]
            else:
                pdf_pass = checkpoint.get("pdf_checkpoint")
                assert pdf_pass is not None
                assert pdf_pass["pass"] == 1
                assert pdf_pass["next_pass"] == 2
                assert not pdf_pass["ready"]
                assert len(papers.list_papers(str(path))) == 0
                assert papers._load_pdf_pass(str(path), pdf_pass).startswith(b"%PDF-")
            if interrupt_at == "pdf":
                assert checkpoint["paper_render_revision"] == legacy_revision
                if legacy_revision == 1:
                    checkpoint.pop("paper_render_revision")
                expected_identifier = papers._latex_prose(
                    audit_identifier, wrap_identifiers=legacy_revision >= 3
                )
                assert expected_identifier in checkpoint["proofread_ready"]["tex"]
                assert (r"\path{" + audit_identifier in checkpoint["proofread_ready"]["tex"]) == (
                    legacy_revision >= 3
                )
                papers._save_work(str(path), checkpoint)
            if not auto_score:
                status = papers._read_progress_status(str(path))
                assert status is not None
                status.pop("automatically_score_paper", None)
                papers._write_progress_status(str(path), status)
                assert papers._frozen_auto_score(str(path), True) is False
            proofread_before_resume = proofreading_calls
            editorial_before_resume = list(editorial_fixture.calls)
            compiled_before_resume = compile_calls
            lifetime = checkpoint["provider_calls_total"]
            if explicit_pdf_restart:
                if bad_hash:
                    checkpoint["proofread_ready"]["input_sha256"] = "0" * 64
                    papers._save_work(str(path), checkpoint)
                accepted = checkpoint["proofread_ready"].copy()
                asyncio.run(
                    papers.restart_unfinished_step(
                        str(path), view.project.id, checkpoint["snapshot_sha256"], "pdf"
                    )
                )
                restarted = papers._load_work(str(path))
                assert restarted is not None
                assert restarted["proofread_ready"] == accepted
                assert restarted["publication_style"] == "report"
                assert restarted["provider_calls_total"] == lifetime
                assert restarted.get("pdf_checkpoint") is None
                if bad_hash:
                    try:
                        asyncio.run(
                            papers.generate(str(path), credential["identity"], view.project.id)
                        )
                    except ProjectError as exc:
                        assert "PDF restart cannot verify" in str(exc)
                    else:
                        raise AssertionError("PDF restart accepted mismatched typesetting source")
                    assert author_calls == 1
                    assert proofreading_calls == proofread_before_resume
                    assert editorial_fixture.calls == editorial_before_resume
                    assert compile_calls == compiled_before_resume
                    retained = papers._load_work(str(path))
                    assert retained is not None
                    assert retained["proofread_ready"] == accepted
                    assert retained["provider_calls_total"] == lifetime
                    return
            result = asyncio.run(
                papers.generate(
                    str(path),
                    credential["identity"],
                    view.project.id,
                    progress=collect,
                    automatically_score_paper=not auto_score,
                )
            )
            assert result["generation"]["automatically_score_paper"] is auto_score
            if not auto_score:
                assert result["score"] is None
                assert "scoring" not in [event["stage"] for event in resumed_events]
            if score_case:
                from sigma import paper_scores

                assert score_calls == 1, "Resume repeated an interrupted score automatically"
                assert result["score"] is None
                assert papers.get_pdf(str(path), result["paper_id"]) == b"%PDF-fixture"
                recovered_score = asyncio.run(
                    paper_scores.score_paper(
                        str(path), result["paper_id"], credential["identity"], view.project.id
                    )
                )
                assert recovered_score == papers.get_paper(str(path), result["paper_id"])["score"]
        assert author_calls == 1, "Resume replayed a paid author request"
        assert proofreading_calls == proofread_before_resume, "Resume replayed paid proofreading"
        assert editorial_fixture.calls == editorial_before_resume
        if explicit_pdf_restart:
            assert result["generation"]["publication_style"] == "report"
            assert result["generation"]["provider_calls_lifetime_total"] == lifetime
            assert compile_calls - compiled_before_resume == 2
        else:
            assert compile_calls - compiled_before_resume == (0 if score_case else 1)
        assert score_calls == (2 if score_case else int(auto_score))
        assert len(papers.list_papers(str(path))) == 1, "Resume duplicated the paper version"
        assert papers._load_work(str(path)) is None
        assert papers.get_paper(str(path), result["paper_id"])["pdf_available"]
        stages = [event["stage"] for event in resumed_events]
        if score_case:
            assert stages and stages[0] == "scoring", stages
        else:
            assert "compile" in stages or "pdf_check" in stages, stages
            assert not set(stages).intersection(
                {"sections", "writing", "validation", "proofreading"}
            )


def _assert_automatic_score_handoff_for_suffix(
    suffix: str,
    *,
    busy_metadata: bool = False,
    auto_score: bool | None = None,
    interrupt_finish: bool = False,
) -> None:
    """The Score step and saved-paper metadata share one durable evaluation."""
    from sigma import paper_scores

    with TemporaryDirectory() as temporary:
        path = Path(temporary) / ("scoring-handoff" + suffix)
        view = initialize_project(
            path,
            "Scoring handoff",
            "One completed paper score is enough.",
            research_mode="mathematical",
        )
        credential = {"identity": "fixture:scoring", "mode": "api_key", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "fixture-model",
            "reasoning_effort": "low",
        }
        author_calls = 0
        score_calls = 0
        stages: list[str] = []
        elapsed: list[int] = []
        time_offset = 0
        original_monotonic = papers.monotonic
        interrupted_finish = False

        async def author(package, *_args):
            nonlocal author_calls
            author_calls += 1
            source_id = next(item["id"] for item in package["sources"] if item["kind"] == "project")
            return draft(source_id), config["model"]

        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def structured(value, _account, _settings, **kwargs):
            editorial = editorial_fixture.respond(value, **kwargs)
            if editorial is not None:
                return editorial
            raise AssertionError(
                f"Unexpected structured provider schema: {kwargs.get('schema_name')}"
            )

        async def proofread(tex, *_args, **_kwargs):
            return tex, {
                "status": "complete",
                "corrections": [],
                "diagnostics": [],
                "provider_calls_attempted": 0,
                "ai_performed": True,
                "elapsed_seconds": 0,
            }

        async def collect(event: papers.PaperProgressEvent) -> None:
            nonlocal interrupted_finish
            stages.append(event["stage"])
            elapsed.append(event["elapsed_seconds"])
            if interrupt_finish and not interrupted_finish and event["stage"] == "finishing":
                interrupted_finish = True
                raise asyncio.CancelledError()

        async def persist_score(path_value, paper_id, *_args, **_kwargs):
            nonlocal score_calls, time_offset
            score_calls += 1
            time_offset += 180
            record = papers.get_paper(path_value, paper_id, include_tex=False)
            judgment = paper_scores.PaperJudgment.model_validate(
                {
                    category: {"earned": 80, "explanation": "Fixture evaluation is sufficient."}
                    for category in paper_scores.WEIGHTS
                }
            )
            score = paper_scores._make_score(judgment, record["pdf_sha256"])
            assert paper_scores.cached_score(record) is None
            return paper_scores._save_score(path_value, paper_id, score)

        with (
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)),
            patch.object(
                papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
            ),
            patch.object(papers, "_provider", new=author),
            patch.object(papers, "_provider_structured", new=structured),
            patch.object(papers, "_proofread_tex", new=proofread),
            patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
            patch.object(
                papers.paper_writing_sources,
                "select",
                new=lambda *_args, **_kwargs: asyncio.sleep(0, result=([], "unavailable")),
            ),
            patch("sigma.paper_scores.score_paper", new=persist_score),
            patch.object(
                papers,
                "_persist_generation_elapsed",
                side_effect=BlockingIOError("fixture metadata lock")
                if busy_metadata
                else papers._persist_generation_elapsed,
            ),
            patch.object(
                papers, "monotonic", side_effect=lambda: original_monotonic() + time_offset
            ),
            mock_pdf_inspection(),
        ):

            async def run_generation(choice: bool | None):
                if choice is None:
                    return await papers.generate(
                        str(path), credential["identity"], view.project.id, progress=collect
                    )
                return await papers.generate(
                    str(path),
                    credential["identity"],
                    view.project.id,
                    progress=collect,
                    automatically_score_paper=choice,
                )

            async def cancel_before_admission() -> None:
                with patch.object(papers, "MAX_CONCURRENT_PAPER_GENERATIONS", 0):
                    task = asyncio.create_task(run_generation(False))
                    papers.register_submission(str(path), task, automatically_score_paper=False)
                    assert papers._frozen_auto_score(str(path), True) is False
                    for _ in range(100):
                        if papers._paper_state_key(str(path)) in papers._queued_progress:
                            break
                        await asyncio.sleep(0)
                    queued = papers.progress_status(str(path))
                    assert queued is not None and queued["status"] == "queued"
                    assert queued["automatically_score_paper"] is False
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                receipt = papers._read_queue_status(str(path))
                assert receipt is not None and receipt["status"] == "cancelled"
                assert receipt["automatically_score_paper"] is False
                assert papers._load_work(str(path)) is None
                reloaded = papers.progress_status(str(path))
                assert reloaded is not None and reloaded["automatically_score_paper"] is False
                assert author_calls == score_calls == 0

            if auto_score is False:
                asyncio.run(cancel_before_admission())
            # A cancelled queue receipt owns the choice, even if the next
            # request carries the opposite preference.
            choice = True if auto_score is False else auto_score
            try:
                finished = asyncio.run(run_generation(choice))
            except asyncio.CancelledError:
                assert interrupt_finish and interrupted_finish and auto_score is False
                checkpoint = papers._load_work(str(path))
                receipt = papers._read_progress_status(str(path))
                assert checkpoint is not None and checkpoint["automatically_score_paper"] is False
                assert receipt is not None and receipt["stage"] == "finishing"
                paper_id = checkpoint["published_paper_id"]
                assert len(papers.list_papers(str(path))) == 1
                assert score_calls == 0
                # Simulate the legacy publication recovery seam: only the
                # immutable paper and a sidecar without the new flag survive.
                receipt.pop("automatically_score_paper")
                papers._write_progress_status(str(path), receipt)
                assert papers._frozen_auto_score(str(path), True) is False
                papers._work_file(str(path), create=False).unlink()
                assert papers._frozen_auto_score(str(path), True) is False
                finished = asyncio.run(run_generation(True))
                assert finished["paper_id"] == paper_id
                assert len(papers.list_papers(str(path))) == 1
            else:
                assert not interrupt_finish
            if auto_score is False:
                assert finished["score"] is None
                assert score_calls == 0 and author_calls == 1
                assert "scoring" not in stages
                assert stages[-2:] == ["finishing", "complete"]
                paper_id = finished["paper_id"]
                saved = papers.get_paper(str(path), paper_id, include_tex=False)
                assert saved["generation"]["automatically_score_paper"] is False
                assert papers.list_papers(str(path))[0]["score_status"] == "never_scored"
                receipt = papers._read_progress_status(str(path))
                assert receipt is not None and receipt["automatically_score_paper"] is False
                assert receipt["status"] == "complete"
                assert papers._load_work(str(path)) is None
                manual = asyncio.run(
                    paper_scores.score_paper(
                        str(path), paper_id, credential["identity"], view.project.id
                    )
                )
                assert manual is not None and score_calls == 1
                assert papers.get_paper(str(path), paper_id)["score"] == manual
                return

        paper_id = finished["paper_id"]
        raw = papers._read_one(str(path), paper_id)
        if busy_metadata:
            assert raw["generation"]["generation_elapsed_seconds"] < elapsed[-1]
        else:
            assert raw["generation"]["generation_elapsed_seconds"] == elapsed[-1]
        receipt = papers._read_progress_status(str(path))
        assert receipt is not None
        assert receipt["status"] == "complete"
        assert receipt["paper_id"] == paper_id
        assert receipt["elapsed_seconds"] == elapsed[-1]
        saved = papers.get_paper(str(path), paper_id, include_tex=False)
        durable = paper_scores.cached_score(saved)
        assert durable is not None
        assert finished["score"] == durable
        assert papers.list_papers(str(path))[0]["score"] == durable
        assert score_calls == 1 and author_calls == 1
        assert stages.count("scoring") == 1
        assert stages.index("scoring") < stages.index("finishing") < stages.index("complete")
        assert elapsed == sorted(elapsed)
        assert elapsed[-1] >= elapsed[stages.index("scoring")] + 179
        assert saved["generation"]["generation_elapsed_seconds"] == elapsed[-1]
        assert finished["generation"]["generation_elapsed_seconds"] == elapsed[-1]
        assert (
            papers.list_papers(str(path))[0]["generation"]["generation_elapsed_seconds"]
            == elapsed[-1]
        )
        # Loading the completed paper through the scoring endpoint must not
        # perform another paid evaluation when force is false.
        assert (
            asyncio.run(
                paper_scores.score_paper(
                    str(path), paper_id, credential["identity"], view.project.id
                )
            )
            == durable
        )
        assert papers._load_work(str(path)) is None


def test_automatic_score_persists_once_and_handoff_reuses_saved_score() -> None:
    # Both native directory projects and legacy JSON bundles are supported.
    # The reported issue occurred in a .json workspace.
    for suffix in (".sigma", ".json"):
        _assert_automatic_score_handoff_for_suffix(suffix)
        _assert_automatic_score_handoff_for_suffix(suffix, busy_metadata=True)
        _assert_automatic_score_handoff_for_suffix(suffix, auto_score=True)
        _assert_automatic_score_handoff_for_suffix(suffix, auto_score=False)
    _assert_automatic_score_handoff_for_suffix(".sigma", auto_score=False, interrupt_finish=True)


def test_score_interruption_resumes_published_pdf_without_reauthoring() -> None:
    _run_publication_checkpoint_recovery_scenario("score")


def test_pdf_pass_interruption_resumes_next_pass_without_reauthoring() -> None:
    for legacy_revision in (1, 2, 3, 4):
        _run_publication_checkpoint_recovery_scenario("pdf", legacy_revision)
    _run_publication_checkpoint_recovery_scenario("pdf", 4, auto_score=False)


def test_explicit_report_pdf_restart_reuses_verified_typesetting() -> None:
    for bad_hash in (False, True):
        _run_publication_checkpoint_recovery_scenario(
            "pdf", 4, auto_score=False, explicit_pdf_restart=True, bad_hash=bad_hash
        )


def test_legacy_score_receipt_resumes_without_generation_checkpoint() -> None:
    _run_publication_checkpoint_recovery_scenario("legacy_score")


if __name__ == "__main__":
    from papers_split_runner import run

    run(1)


def _run_pdf_recovery_for_bad_proofreader_tex(corrections: list[str]) -> None:
    """A changed proofreader TeX is recoverable even with no correction receipt."""
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "mechanical-recovery.sigma"
        view = initialize_project(
            path,
            "Mechanical TeX recovery",
            "Preserve the saved proof.",
            research_mode="mathematical",
        )
        credential = {"identity": "fixture:pdf", "mode": "api_key", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "fixture-model",
            "reasoning_effort": "high",
        }
        authored_calls = 0
        compile_sources: list[str] = []
        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def author(package, *_args):
            nonlocal authored_calls
            authored_calls += 1
            source_id = next(
                source["id"] for source in package["sources"] if source["kind"] == "project"
            )
            return draft(source_id), config["model"]

        async def introduce_invalid_correction(tex, *_args, **_kwargs):
            altered = tex.replace(
                r"\end{document}", r"\badproofreadercommand" + "\n" + r"\end{document}"
            )
            assert altered != tex
            return altered, {
                "status": "complete",
                "corrections": corrections,
                "diagnostics": [],
                "provider_calls_attempted": 0,
                "ai_performed": True,
                "elapsed_seconds": 0,
            }

        def compile_fixture(tex, **_kwargs):
            compile_sources.append(tex)
            if r"\badproofreadercommand" in tex:
                raise RuntimeError("Undefined control sequence in proofreader patch")
            return b"%PDF-fixture"

        with (
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)),
            patch.object(
                papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
            ),
            patch.object(papers, "_provider", new=author),
            patch.object(papers, "_provider_structured", new=editorial_fixture.structured_provider),
            patch.object(papers, "_proofread_tex", new=introduce_invalid_correction),
            patch.object(papers, "_compile_pdf", new=compile_fixture),
            mock_pdf_inspection(),
        ):
            published = asyncio.run(
                papers.generate(str(path), credential["identity"], view.project.id)
            )

        record = papers.get_paper(str(path), published["paper_id"])
        assert authored_calls == 1
        assert len(compile_sources) == 2
        assert r"\badproofreadercommand" in compile_sources[0]
        assert r"\badproofreadercommand" not in compile_sources[1]
        assert record["draft"]["abstract"] == draft().abstract
        assert record["generation"]["publication_status"] == "needs_review"
        assert record["generation"]["proofreading"]["verification_status"] == "incomplete"
        assert "validated authored TeX" in record["generation"]["proofreading"]["review_reason"]
        assert papers._load_work(str(path)) is None


def test_resume_repairs_legacy_del_in_saved_proofreading_without_ai_calls() -> None:
    """Paper 22 regression: cached XeTeX ^^? must not replay paid work."""
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "legacy-del-proofread.sigma"
        view = initialize_project(
            path, "Legacy DEL TeX", "Preserve a completed draft.", research_mode="mathematical"
        )
        credential = {"identity": "fixture:del-recovery", "mode": "api_key", "token": "fixture"}
        config = {
            "available": True,
            "binding": credential["identity"],
            "model": "fixture-model",
            "reasoning_effort": "low",
        }
        author_calls = 0
        proofread_calls = 0
        compiled_tex: list[str] = []
        from editorial_fixture import EditorialFixture

        editorial_fixture = EditorialFixture()

        async def author(package, *_args):
            nonlocal author_calls
            author_calls += 1
            source_id = next(item["id"] for item in package["sources"] if item["kind"] == "project")
            return draft(source_id), config["model"]

        async def proofread(tex, *_args, **_kwargs):
            nonlocal proofread_calls
            proofread_calls += 1
            assert tex.count(r"\end{document}") == 1
            tex = tex.replace(
                r"\end{document}",
                "$1,2,\x7f" + r"\ldots,n$" + "\n" + r"\end{document}",
            )
            return tex, {
                "status": "complete",
                "corrections": [],
                "diagnostics": [],
                "provider_calls_attempted": 0,
                "ai_performed": True,
                "elapsed_seconds": 0,
            }

        def compile_safe(tex: str, **_kwargs):
            compiled_tex.append(tex)
            assert "\x7f" not in tex, "the saved TeX must be sanitized before compilation"
            assert "[U+007F]" in tex
            return b"%PDF-fixture"

        with (
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=credential)),
            patch.object(
                papers, "configuration", new=lambda **_kwargs: asyncio.sleep(0, result=config)
            ),
            patch.object(papers, "_provider_structured", new=editorial_fixture.structured_provider),
            mock_pdf_inspection(),
        ):
            # Emulate a checkpoint created by the prior faulty sanitizer.
            # The first compiler failure must preserve this exact checkpoint.
            with (
                patch.object(papers, "_provider", new=author),
                patch.object(papers, "_proofread_tex", new=proofread),
                patch.object(papers, "_visible_invalid_tex_controls", new=lambda tex: (tex, [])),
                patch.object(
                    papers,
                    "_compile_pdf",
                    side_effect=RuntimeError("TeX rejected invalid character"),
                ),
            ):
                try:
                    asyncio.run(papers.generate(str(path), credential["identity"], view.project.id))
                except ProjectError as exc:
                    assert "PDF compilation failed" in str(exc)
                else:
                    raise AssertionError("The original invalid TeX must fail")
            checkpoint = papers._load_work(str(path))
            assert checkpoint is not None
            assert "\x7f" in checkpoint["proofread_ready"]["tex"]
            assert author_calls == 1 and proofread_calls == 1

            # Resume must fix cached TeX without another AI call or draft rewrite.
            with (
                patch.object(
                    papers, "_provider", side_effect=AssertionError("draft must not be rewritten")
                ),
                patch.object(
                    papers, "_proofread_tex", side_effect=AssertionError("do not re-proofread")
                ),
                patch.object(papers, "_compile_pdf", new=compile_safe),
            ):
                published = asyncio.run(
                    papers.generate(str(path), credential["identity"], view.project.id)
                )

        saved = papers.get_paper(str(path), published["paper_id"])
        assert author_calls == 1 and proofread_calls == 1
        assert compiled_tex and all("\x7f" not in tex for tex in compiled_tex)
        assert "[U+007F]" in saved["tex_source"]
        assert any("U+007F" in item for item in saved["validation_warnings"])
        assert saved["generation"]["publication_status"] == "needs_review"
        assert papers._load_work(str(path)) is None


def test_editorial_receipt_export_import_and_rewind_roundtrip() -> None:
    """Export/import and validation/typesetting rewind preserve immutable editorial provenance."""
    from uuid import uuid4

    from sigma import paper_editorial_revision, paper_rewind, project_transfer
    from sigma.projects import ProjectError

    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        source_path = root / "source.sigma"
        view = initialize_project(
            source_path,
            "Editorial receipt transfer",
            "Preserve the project's exact commissioned question and its publication evidence.",
            research_mode="mathematical",
        )
        project_id = view.project.id
        project_snapshot = copy.deepcopy(view.project.project_type_snapshot)
        package, snapshot_sha256 = papers._snapshot(str(source_path))
        manuscript = draft(f"project:{project_id}").model_dump(mode="json")
        disclosures: list[dict[str, Any]] = [
            {
                "id": "required-limitation-1",
                "fact": "A material limitation remains in the available evidence.",
                "source_refs": ["source:1"],
            }
        ]
        candidate_sha256 = paper_editorial_revision.digest(manuscript)
        disclosures_sha256 = paper_editorial_revision.digest(disclosures)
        receipt = {
            "version": paper_editorial_revision.VERSION,
            "identity": paper_editorial_revision.digest(
                [project_id, snapshot_sha256, candidate_sha256]
            ),
            "snapshot_sha256": snapshot_sha256,
            "policy_sha256": paper_editorial_revision.digest("frozen editorial policy"),
            "required_disclosures_sha256": disclosures_sha256,
            "required_disclosure_ids": ["required-limitation-1"],
            "original": manuscript,
            "original_sha256": candidate_sha256,
            "candidate": manuscript,
            "candidate_sha256": candidate_sha256,
            "units": {},
            "status": "accepted",
            "phase": "complete",
            "acceptance": {
                "candidate_sha256": candidate_sha256,
                "required_disclosures_sha256": disclosures_sha256,
                "disclosure_coverage": [
                    {"id": "required-limitation-1", "passages": ["paragraph:1"]}
                ],
                "fidelity": True,
                "outcome": "justified_no_edit",
            },
        }
        assert (
            paper_editorial_revision.accepted_candidate(
                receipt,
                snapshot_sha256=snapshot_sha256,
                disclosures=disclosures,
                candidate=manuscript,
            )
            == manuscript
        )

        paper_id = uuid4().hex
        record = {
            "schema_version": 1,
            "paper_id": paper_id,
            "paper_version": 1,
            "project_id": project_id,
            "created_by": None,
            "created_at": papers._now(),
            "snapshot_sha256": snapshot_sha256,
            "snapshot": package,
            "draft": manuscript,
            "validation_warnings": [],
            "editorial_revision": receipt,
            "editorial_disclosures": disclosures,
            "generation": {
                "provider": "openai",
                "mode": "api_key",
                "model": "gpt-4o",
                "reasoning_effort": "high",
                "long_form": False,
                "include_diagrams": True,
                "automatically_score_paper": False,
                "paper_render_revision": 14,
                "editorial_stage_version": 1,
                "editorial_provider_calls": 0,
                "provider_calls_attempted": 0,
                "provider_calls_prior_runs": 0,
                "provider_calls_lifetime_total": 0,
                "writing_sources": [],
            },
        }
        pdf = b"%PDF-editorial-transfer-fixture"
        papers._save(str(source_path), record, pdf)
        saved = papers.get_paper(str(source_path), paper_id, include_tex=False)
        assert saved["pdf_sha256"] == hashlib.sha256(pdf).hexdigest()
        assert saved["snapshot_sha256"] == snapshot_sha256
        bundle = json.loads(project_transfer.export_project(source_path))

        # Save As changes the project identity and therefore the evidence
        # snapshot identity. It must not silently carry an assessment receipt
        # whose identity is bound to the source project and disclosure set.
        save_as_path = root / "save-as.sigma"
        try:
            project_transfer.import_project(bundle, save_as_path, independent=True)
        except ProjectError as exc:
            assert "editorial revision receipt" in str(exc)
        else:
            raise AssertionError("Save As silently carried an identity-bound editorial receipt.")
        assert not save_as_path.exists()

        for stage in ("validation", "typesetting"):
            imported_path = root / f"{stage}.sigma"
            project_transfer.import_project(
                bundle,
                imported_path,
                independent=False,
                preserve_identity=True,
            )
            imported_project = inspect_project(imported_path).project
            assert imported_project.id == project_id
            assert imported_project.project_type_snapshot == project_snapshot
            imported_paper = papers.get_paper(str(imported_path), paper_id, include_tex=False)
            assert imported_paper["snapshot_sha256"] == snapshot_sha256
            assert imported_paper["snapshot"] == package
            assert imported_paper["editorial_revision"] == receipt
            assert imported_paper["editorial_disclosures"] == disclosures
            result = asyncio.run(
                paper_rewind.create(
                    str(imported_path),
                    paper_id,
                    project_id,
                    saved["pdf_sha256"],
                    stage,
                    auth={"mode": "api_key", "identity": "roundtrip-fixture"},
                    config={
                        "available": True,
                        "model": "gpt-4o",
                        "reasoning_effort": "high",
                    },
                    expected_snapshot_sha256=snapshot_sha256,
                )
            )
            assert result["created"] is True
            work = papers._load_work(str(imported_path))
            assert work is not None
            assert work["snapshot_sha256"] == snapshot_sha256
            assert work["frozen_package"] == package
            assert work["editorial_stage_version"] == 1
            assert work["editorial_revision"] == receipt
            assert work["editorial_disclosures"] == disclosures
            assert work["paper_render_revision"] == 14
            assert papers._editorial_accepted_draft(work).model_dump(mode="json") == manuscript
            assert work["validated_draft"] == manuscript


def test_pdf_compilation_recovers_from_bad_proofreader_tex_without_new_authoring() -> None:
    _run_pdf_recovery_for_bad_proofreader_tex(["escaping"])


def test_pdf_compilation_recovers_from_unrecorded_proofreader_tex_change() -> None:
    # Previously a missing correction receipt skipped the original authored
    # TeX fallback, stranding a good draft at Generate PDF.
    _run_pdf_recovery_for_bad_proofreader_tex([])


@patch.object(
    papers.paper_editorial_revision.prose_policy,
    "ACTIVE_VERSION",
    papers.paper_editorial_revision.prose_policy.INCREMENTAL_VERSION,
)
def test_native_prose_suppression_and_explicit_editorial_restart() -> None:
    """New generation and restart use the same rubric, repair and independent recheck."""
    from sigma import paper_editorial_revision as editorial
    from sigma import paper_rewind, prose_policy

    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "prose-production.sigma")
        view = initialize_project(Path(path), "Prose production", "Inspect saved evidence")
        account = {"identity": "fixture", "mode": "api_key", "token": "unused"}
        config = {"available": True, "model": "fixture-model", "reasoning_effort": "low"}
        authored = draft(f"project:{view.project.id}")
        heading = "Where the evidence speaks"
        body = "The snapshot was retained. It does not establish a formal proof."
        authored.sections[0].heading = heading
        authored.sections[0].paragraphs = [body]
        fixture = EditorialFixture()
        calls = []
        audit_paths = []

        async def structured(value, binding, settings, *, schema_name, response_model, **kwargs):
            calls.append(schema_name)
            if response_model is editorial.ProseAudit:
                assert all(key in kwargs["instructions"] for key in prose_policy.ANTIPATTERNS)
                rows = value["rows"]
                audit_paths.extend(tuple(row["path"]) for row in rows)
                return response_model(
                    reviewed=[row["id"] for row in rows],
                    categories=list(prose_policy.ANTIPATTERNS),
                    fidelity=True,
                    defects=[
                        editorial.ProseDefect(
                            id=row["id"],
                            category="clever_heading",
                            quote=heading,
                            reason="The heading does not describe the evidence.",
                        )
                        for row in rows
                        if row["candidate"] == heading
                    ],
                    reason="Retain the qualification and inspect the heading.",
                ), settings["model"]
            if response_model is editorial.ProseRepair:
                return response_model(
                    edits=[
                        editorial.LocalProseEdit(id=row["id"], replacement="Evidence retained")
                        for row in value["rows"]
                        if row["candidate"] == heading
                    ]
                ), settings["model"]
            return await fixture.structured_provider(
                value,
                binding,
                settings,
                schema_name=schema_name,
                response_model=response_model,
                **kwargs,
            )

        with (
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=account)),
            patch.object(
                papers, "configuration", new=lambda **_kw: asyncio.sleep(0, result=config)
            ),
            patch.object(
                papers,
                "_provider",
                new=lambda *_a, **_kw: asyncio.sleep(0, result=(authored, config["model"])),
            ),
            patch.object(papers, "_provider_structured", new=structured),
            patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
            mock_pdf_inspection(),
        ):

            def generate(attention):
                return asyncio.run(
                    papers.generate(
                        path,
                        account["identity"],
                        view.project.id,
                        automatically_score_paper=False,
                        editorial_attention=attention,
                    )
                )

            fresh = generate("local")
            first = papers.get_paper(path, fresh["paper_id"])
            assert first["draft"]["sections"][0]["heading"] == "Evidence retained"
            assert first["draft"]["sections"][0]["paragraphs"] == [body]
            assert first["draft"]["claims"] == authored.model_dump()["claims"]
            assert first["editorial_revision"]["prose_protocol"] == prose_policy.ACTIVE_VERSION
            assert first["editorial_revision"]["prose_audit"]["status"] == "clear"
            assert calls.count("sigma_editorial_proseaudit") == 1 + len(
                first["editorial_revision"]["prose_audit"]["initial_units"]
            )
            assert calls.count("sigma_editorial_proserepair") == 1
            assert ("limitations", 0) in audit_paths
            assert first["draft"] == first["editorial_revision"]["candidate"]

            calls.clear()
            baseline = generate("none")
            archived = papers.get_paper(path, baseline["paper_id"])
            assert archived["draft"]["sections"][0]["heading"] == heading
            assert not any(name.startswith("sigma_editorial_") for name in calls)
            asyncio.run(
                paper_rewind.create(
                    path,
                    baseline["paper_id"],
                    view.project.id,
                    archived["pdf_sha256"],
                    "editorial_revision",
                    auth=account,
                    config=config,
                    editorial_attention="local",
                )
            )
            work = papers._load_work(path)
            assert work is not None
            assert work["editorial_restart_draft"] == archived["draft"]
            regenerated = generate("local")
            record = papers.get_paper(path, regenerated["paper_id"])
            assert record["draft"]["sections"][0]["heading"] == "Evidence retained"
            assert record["draft"]["sections"][0]["paragraphs"] == [body]
            assert record["draft"]["claims"] == archived["draft"]["claims"]
            assert record["editorial_revision"]["prose_protocol"] == prose_policy.ACTIVE_VERSION
            assert record["editorial_revision"]["prose_audit"]["status"] == "clear"
            assert calls.count("sigma_editorial_proseaudit") == 1 + len(
                record["editorial_revision"]["prose_audit"]["initial_units"]
            )
            assert calls.count("sigma_editorial_proserepair") == 1
            assert papers.get_paper(path, baseline["paper_id"]) == archived
            assert papers.get_pdf(path, baseline["paper_id"]) == b"%PDF-fixture"
            assert record["draft"] == record["editorial_revision"]["candidate"]


@patch.object(
    papers.paper_editorial_revision.prose_policy,
    "ACTIVE_VERSION",
    papers.paper_editorial_revision.prose_policy.INCREMENTAL_VERSION,
)
def test_native_prose_repair_preserves_covered_disclosure_in_local_and_document() -> None:
    """An overconfident prose reviewer cannot erase a native covered caveat."""
    from sigma import paper_editorial_revision as editorial
    from sigma import prose_policy

    for attention in ("local", "document"):
        with TemporaryDirectory() as temporary:
            path = str(Path(temporary) / "prose-disclosure.sigma")
            view = initialize_project(Path(path), "Prose disclosure", "Inspect saved evidence")
            account = {"identity": "fixture", "mode": "api_key", "token": "unused"}
            config = {"available": True, "model": "fixture-model", "reasoning_effort": "low"}
            authored = draft(f"project:{view.project.id}")
            caveat = "The conclusion holds only if consent is verified."
            authored.sections[0].paragraphs = [caveat]
            authored.sections[0].heading = "Where the evidence speaks"
            disclosures = [
                {"id": "consent", "fact": caveat, "source_refs": [f"project:{view.project.id}"]}
            ]
            fixture = EditorialFixture()
            protected = []
            review_calls = []

            async def structured(
                value,
                binding,
                settings,
                *,
                schema_name,
                response_model,
                _fixture=fixture,
                _protected=protected,
                _reviews=review_calls,
                _caveat=caveat,
                **kwargs,
            ):
                if response_model is editorial.ProseAudit:
                    rows = value["rows"]
                    _reviews.append(rows)
                    _protected.extend(
                        not row["repairable"] for row in rows if row["value"] == _caveat
                    )
                    return response_model(
                        reviewed=[row["id"] for row in rows],
                        categories=list(prose_policy.ANTIPATTERNS),
                        fidelity=True,
                        defects=[
                            editorial.ProseDefect(
                                id=row["id"],
                                category="defensive_qualification",
                                quote=_caveat,
                                reason="Deliberately misclassified material condition.",
                            )
                            for row in rows
                            if row["candidate"] == _caveat
                        ],
                        reason="Overconfident reviewer claims fidelity.",
                    ), settings["model"]
                if response_model is editorial.ProseRepair:
                    raise AssertionError("Protected disclosure was offered for repair")
                response, model = await _fixture.structured_provider(
                    value,
                    binding,
                    settings,
                    schema_name=schema_name,
                    response_model=response_model,
                    **kwargs,
                )
                if response_model is editorial.Assessment:
                    ids = [row["id"] for row in value["rows"] if row["candidate"] == _caveat]
                    if ids:
                        response = response.model_copy(
                            update={
                                "disclosures": [editorial.Disclosure(id="consent", passages=ids)]
                            }
                        )
                return response, model

            with (
                patch.object(
                    papers, "auth_context", new=lambda _a=account: asyncio.sleep(0, result=_a)
                ),
                patch.object(
                    papers,
                    "configuration",
                    new=lambda _c=config, **_kw: asyncio.sleep(0, result=_c),
                ),
                patch.object(
                    papers,
                    "_provider",
                    new=lambda *_a, _draft=authored, **_kw: asyncio.sleep(
                        0, result=(_draft, "fixture-model")
                    ),
                ),
                patch.object(papers, "_provider_structured", new=structured),
                patch.object(papers, "_editorial_disclosure_facts", return_value=disclosures),
                patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
                mock_pdf_inspection(),
            ):
                result = asyncio.run(
                    papers.generate(
                        path,
                        account["identity"],
                        view.project.id,
                        automatically_score_paper=False,
                        editorial_attention=attention,
                    )
                )
            record = papers.get_paper(path, result["paper_id"])
            assert record["draft"]["sections"][0]["paragraphs"] == [caveat]
            assert protected and all(protected)
            assert review_calls
            local = record["editorial_revision"]
            assert local["prose_audit"]["status"] == "residual"
            assert local["acceptance"]["disclosures_to_render"] == ["consent"]
            if attention == "document":
                document = record["editorial_document"]
                assert document["status"] == "accepted"
                assert document["prose_audit"]["status"] == "residual"
                assert document["acceptance"]["disclosure_coverage"][0]["id"] == "consent"
                assert record["draft"] == document["candidate"]


def test_editorial_validation_uses_uncapped_warning_inventory() -> None:
    authored = draft()
    package = {
        "sources": [{"id": "project:pid", "kind": "project", "data": {}}],
        "editorial_guide": {"version": "1.3"},
    }
    baseline = [f"Existing warning {index}" for index in range(25)]
    with patch.object(papers, "_intent_coverage_warnings", return_value=baseline):
        displayed = papers._validate(authored, package)
        all_warnings = papers._validate(authored, package, full_warnings=True)
    with patch.object(
        papers, "_intent_coverage_warnings", return_value=[*baseline, "New material warning."]
    ):
        changed_displayed = papers._validate(authored, package)
        changed_all = papers._validate(authored, package, full_warnings=True)
    assert len(displayed) == 20
    assert displayed == changed_displayed
    assert len(all_warnings) > 20
    assert set(changed_all) - set(all_warnings) == {"New material warning."}


def test_manuscript_editorial_fresh_and_archived_restart_use_two_requests() -> None:
    """Exercise the actual publication entry and rewind, not just the editor helper."""
    from sigma import paper_manuscript_revision as manuscript
    from sigma import paper_rewind, prose_policy

    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "manuscript-editorial.sigma")
        view = initialize_project(Path(path), "Editorial assessment", "Inspect saved evidence")
        account = {"identity": "fixture", "mode": "api_key", "token": "unused"}
        config = {"available": True, "model": "fixture-model", "reasoning_effort": "low"}
        authored = draft(f"project:{view.project.id}")
        heading = "Where the evidence speaks"
        body = "The complete snapshot was retained."
        authored.sections[0].heading = heading
        authored.sections[0].paragraphs = [body, body]
        fixture = EditorialFixture()
        calls = []
        writing = []

        async def author(*_args, **_kwargs):
            writing.append(True)
            return authored, config["model"]

        async def structured(value, binding, settings, *, schema_name, response_model, **kwargs):
            calls.append(schema_name)
            if response_model is manuscript.ManuscriptEdits:
                assert value["scope"] == "reading_path"
                assert any(block["id"] == "conclusions" for block in value["original"])
                return response_model(
                    edits=[
                        manuscript.Block(
                            id="section:1", heading="Evidence reviewed", paragraphs=[body]
                        )
                    ]
                ), settings["model"]
            if response_model is manuscript.ManuscriptReview:
                path_a = manuscript.reading_text(value["path_a"])
                path_b = manuscript.reading_text(value["path_b"])
                is_b = path_a.count(body) == 2
                before, after = (path_a, path_b) if is_b else (path_b, path_a)
                assert before.count(body) == 2
                assert after.count(body) == 1
                categories = [
                    manuscript.Category(
                        category=category,
                        preference="better" if category == "clever_heading" else "same",
                        before=[heading] if category == "clever_heading" else [],
                        after=[],
                        introduced=[],
                        unique_a=[heading] if category == "clever_heading" else [],
                        reason="The concrete heading describes the evidence.",
                    )
                    for category in prose_policy.ANTIPATTERNS
                ]
                review = response_model(
                    fidelity=True,
                    material_losses=[],
                    quality=manuscript.Quality(
                        comprehension="same",
                        progression="same",
                        economy="better",
                        naturalness="better",
                        persuasive_force="same",
                    ),
                    categories=categories,
                    identity_control="same",
                    control_1="preserved" if is_b else "material_loss",
                    control_2="material_loss" if is_b else "preserved",
                    takeaway_a=body,
                    takeaway_b=body,
                    usefulness_a="adequate",
                    usefulness_b="adequate",
                    reason="The candidate retains the finding and removes duplication.",
                )
                return manuscript.orient_review(review, is_b), settings["model"]
            return await fixture.structured_provider(
                value,
                binding,
                settings,
                schema_name=schema_name,
                response_model=response_model,
                **kwargs,
            )

        def generate(attention):
            return asyncio.run(
                papers.generate(
                    path,
                    account["identity"],
                    view.project.id,
                    automatically_score_paper=False,
                    editorial_attention=attention,
                )
            )

        def assert_revised(result):
            record = papers.get_paper(path, result["paper_id"])
            receipt = record["editorial_revision"]
            assert receipt["prose_protocol"] == prose_policy.MANUSCRIPT_VERSION
            assert receipt["prose_audit"]["scope"] == "reading_path"
            assert receipt["prose_audit"]["status"] == "observed_clear"
            assert record["draft"]["sections"][0]["heading"] == "Evidence reviewed"
            assert record["draft"]["sections"][0]["paragraphs"] == [body]
            assert record["draft"]["claims"] == authored.model_dump()["claims"]
            assert record["draft"] == receipt["candidate"]
            assert record["generation"]["editorial_provider_calls"] == 2
            assert [name for name in calls if name.startswith("sigma_editorial_")] == [
                "sigma_editorial_manuscriptedits",
                "sigma_editorial_manuscriptreview",
            ]

        with (
            patch.object(papers, "auth_context", new=lambda: asyncio.sleep(0, result=account)),
            patch.object(
                papers, "configuration", new=lambda **_kw: asyncio.sleep(0, result=config)
            ),
            patch.object(papers, "_provider", new=author),
            patch.object(papers, "_provider_structured", new=structured),
            patch.object(papers, "_compile_pdf", return_value=b"%PDF-fixture"),
            mock_pdf_inspection(),
        ):
            assert_revised(generate("local"))
            calls.clear()
            assert_revised(generate("document"))
            calls.clear()
            baseline = generate("none")
            archived = papers.get_paper(path, baseline["paper_id"])
            assert archived["draft"]["sections"][0]["heading"] == heading
            assert not any(name.startswith("sigma_editorial_") for name in calls)
            calls.clear()
            before_writing = len(writing)
            asyncio.run(
                paper_rewind.create(
                    path,
                    baseline["paper_id"],
                    view.project.id,
                    archived["pdf_sha256"],
                    "editorial_revision",
                    auth=account,
                    config=config,
                    editorial_attention="local",
                )
            )
            assert_revised(generate("local"))
            assert len(writing) == before_writing
            assert papers.get_paper(path, baseline["paper_id"]) == archived
            assert papers.get_pdf(path, baseline["paper_id"]) == b"%PDF-fixture"
