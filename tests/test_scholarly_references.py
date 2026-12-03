"""Provider-free scholarly metadata extraction and integrity controls."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sigma import (
    paper_source_citations,
    papers,
    project_evidence,
    research_sessions,
    research_supplied_evidence,
    scholarly_metadata,
    scholarly_references,
)
from sigma.projects import initialize_project


def _document(extra: str = "") -> str:
    return (
        "<html><head>"
        '<meta name="citation_title" content="Synthetic theorem">'
        '<meta name="citation_author" content="Example, Alice">'
        '<meta name="citation_author" content="Example, Bob">'
        '<meta name="citation_publication_date" content="2024/01/02">'
        '<meta name="citation_journal_title" content="Synthetic Journal">'
        '<meta name="citation_doi" content="10.1234/synthetic">'
        + extra
        + "</head><body><p>Exact synthetic theorem statement.</p></body></html>"
    )


def test_explicit_bibliographic_fields_and_exact_raw_identity() -> None:
    raw = _document().encode()
    url = "https://example.org/paper"
    excerpt = "Exact synthetic theorem statement."
    metadata = scholarly_metadata.extract_html(raw.decode(), url)
    assert metadata is not None
    assert metadata["authors"] == ["Example, Alice", "Example, Bob"]
    assert metadata["year"] == "2024"
    assert metadata["locator"] == "https://doi.org/10.1234/synthetic"
    row = {
        "status": "retrieved",
        "content_type": "text/html",
        "resolved_url": url,
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "excerpt": excerpt,
        "excerpt_sha256": hashlib.sha256(excerpt.encode()).hexdigest(),
        "scholarly_metadata": metadata,
    }
    assert scholarly_metadata.verified_metadata(row, raw) == metadata
    assert scholarly_metadata.verified_metadata(row, raw + b" ") is None
    assert scholarly_metadata.verified_metadata(dict(row, status="unavailable"), raw) is None
    assert scholarly_metadata.verified_metadata(dict(row, excerpt="forged"), raw) is None
    assert (
        scholarly_metadata.verified_metadata(
            dict(row, scholarly_metadata=dict(metadata, year="2025")), raw
        )
        is None
    )


def test_missing_conflicting_and_untrusted_metadata() -> None:
    url = "https://example.org/paper"
    assert scholarly_metadata.extract_html("<p>A theorem by Alice.</p>", url) is None
    assert (
        scholarly_metadata.extract_html(
            _document('<meta name="citation_title" content="Different title">'), url
        )
        is None
    )
    assert (
        scholarly_metadata.extract_html(
            _document().replace('name="citation_journal_title"', 'name="irrelevant"'), url
        )
        is None
    )
    assert scholarly_metadata.extract_html(_document(), "file:///tmp/paper") is None


def _package() -> dict:
    excerpt = "Exact synthetic theorem statement."
    raw = _document().encode()
    url = "https://example.org/paper"
    metadata = scholarly_metadata.extract_html(raw.decode(), url)
    row = {
        "status": "retrieved",
        "content_type": "text/html",
        "resolved_url": url,
        "content_sha256": hashlib.sha256(raw).hexdigest(),
        "excerpt": excerpt,
        "excerpt_sha256": hashlib.sha256(excerpt.encode()).hexdigest(),
        "scholarly_metadata": metadata,
    }
    return {
        "sources": [
            {
                "id": "source-1",
                "kind": "uploaded_link",
                "data": row,
                "scholarly_reference": metadata,
            },
            {
                "id": "source-2",
                "kind": "external_scholarly_source",
                "data": row,
                "scholarly_reference": metadata,
            },
            {"id": "artifact-1", "kind": "artifact", "data": row},
        ]
    }


def _claim(source: str, claim_id: str = "C1") -> dict:
    return {
        "id": claim_id,
        "statement": "We invoke the Example theorem.",
        "reasoning": "This step depends on the published theorem.",
        "evidence_refs": [source],
        "scholarly_dependencies": [
            {
                "name": "Example theorem",
                "source_ref": source,
                "quotation": "Exact synthetic theorem statement.",
            }
        ],
    }


def test_dependency_identity_deduplication_and_invalid_claim_links() -> None:
    package = _package()
    audit, bibliography = scholarly_references.resolve(
        [_claim("source-1"), _claim("source-2", "C2")], package
    )
    assert len(bibliography) == 1
    assert [row["status"] for row in audit] == ["source_linked", "source_linked"]
    assert all(row["citation_key"] == bibliography[0]["key"] for row in audit)
    assert scholarly_references.resolve([_claim("artifact-1")], package)[1] == []
    claim = _claim("source-1")
    claim["evidence_refs"] = ["artifact-1"]
    audit, bibliography = scholarly_references.resolve([claim], package)
    assert not bibliography
    assert audit[0]["reason"] == "source_not_linked_to_claim"
    claim = _claim("source-1")
    claim["scholarly_dependencies"][0]["quotation"] = "Invented supporting quotation."
    audit, bibliography = scholarly_references.resolve([claim], package)
    assert not bibliography
    assert audit[0]["reason"] == "missing_or_nonmatching_exact_quotation"
    claim = _claim("source-1")
    claim["scholarly_dependencies"] = []
    claim["statement"] = (
        "Hermite–Lindemann gives the first case; Ax’s differential theorem is needed."
    )
    audit, bibliography = scholarly_references.resolve([claim], package)
    assert not bibliography
    assert {row["name"] for row in audit} == {
        "Hermite–Lindemann",
        "Ax’s differential theorem",
    }


def test_catalog_is_bounded_and_excludes_unread_or_fabricated_artifacts() -> None:
    package = _package()
    assert set(scholarly_references.catalog(package)) == {"source-1", "source-2"}
    assert not scholarly_references.prompt_catalog(package, max_bytes=10)
    supplied = scholarly_references.prompt_catalog(package, allowed_refs={"source-2"})
    assert len(supplied) == 1
    assert supplied[0]["excerpt"] == "Exact synthetic theorem statement."
    package["sources"][0]["source_material_scope"] = {"disposition": "current_unread"}
    assert set(scholarly_references.catalog(package)) == {"source-2"}


def test_receipt_to_paper_catalog_and_tex() -> None:
    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "scholarly.sigma")
        initialize_project(Path(path), "Scholarly evidence", "Inspect an explicit theorem.")
        url = "https://example.org/paper"
        link = project_evidence.add_link(path, url)
        entry = {"id": "uploaded-link:" + link["id"], "url": url}
        session_id = "11111111-1111-4111-8111-111111111111"
        raw = _document().encode()
        with patch.object(
            research_supplied_evidence, "_fetch_url", return_value=(raw, "text/html", url)
        ) as fetch:
            row = research_supplied_evidence.compile_entry(path, entry, session_id)
        fetch.assert_called_once_with(url)
        assert row["status"] == "retrieved", row
        assert row["excerpt"] == "Exact synthetic theorem statement."
        session = {
            "id": session_id,
            "created_at": "2026-01-01T00:00:00+00:00",
            "supplied_evidence_compilation": {"status": "completed", "sources": [row]},
        }
        project = {"id": "paper-project", "investigation_type": "mathematical", "strategies": []}
        with (
            patch(
                "sigma.api.export_project_view",
                return_value={"project": project, "research_sessions": [session]},
            ),
            patch.object(research_supplied_evidence, "_fetch_url") as forbidden_fetch,
        ):
            package, snapshot_hash = papers._snapshot(path)
        forbidden_fetch.assert_not_called()
        assert entry["id"] in scholarly_references.catalog(package)
        assert scholarly_references.prompt_catalog(package)[0]["source_ref"] == entry["id"]
        claim = _claim(entry["id"])
        claim["status"] = "established"
        draft = papers.PaperDraft.model_validate(
            {
                "title": "An exact scholarly dependency",
                "abstract": (
                    "This synthetic manuscript demonstrates exact source identity, "
                    "claim linkage and reproducible scholarly citation rendering."
                ),
                "abstract_claim_ids": ["C1"],
                "problem_framing": ["We inspect a specific named theorem."],
                "problem_framing_claim_ids": ["C1"],
                "methods": ["We read the exact stored extract."],
                "methods_claim_ids": ["C1"],
                "claims": [claim],
                "sections": [
                    {
                        "heading": "Theorem dependency",
                        "paragraphs": [
                            "We invoke the Example theorem.",
                            "Ax’s differential theorem would require a separate source.",
                        ],
                        "claim_ids": ["C1"],
                    }
                ],
                "limitations": ["The fixture does not independently verify applicability."],
                "open_obligations": [],
                "conclusions": ["The source citation is linked, not a formal proof."],
                "conclusion_claim_ids": ["C1"],
                "validation_warnings": [],
            }
        )
        audit, bibliography = scholarly_references.resolve_draft(draft.model_dump(), package)
        assert len(bibliography) == 1
        assert any(row["status"] == "unresolved" and row["claim_id"] is None for row in audit)
        assert any(
            "Unresolved scholarly citation dependencies" in item
            for item in papers._validate(draft, package)
        )
        tex = papers._tex(
            draft, [], snapshot_hash, scholarly_audit=audit, scholarly_bibliography=bibliography
        )
        key = bibliography[0]["key"]
        assert r"\cite{" + key + "}" in tex
        assert tex.count(r"\bibitem{" + key + "}") == 1
        assert "Synthetic Journal" in tex
        assert "https://doi.org/10.1234/synthetic" in tex
        assert "bibliographic compliance has not been established" in tex
        assert "Ax" in tex and "unresolved scholarly citation" in tex
        assert not papers._tex_static_diagnostics(tex)
        # Neither raw-byte corruption nor a coordinated excerpt/hash edit
        # may create a scholarly citation from the same historical receipt.
        snapshot = row["snapshot_path"]
        project_evidence._write(path, {snapshot + ".bin": raw + b"corruption"})
        assert scholarly_references._exact_saved_metadata(path, session_id, row) is None
        project_evidence._write(path, {snapshot + ".bin": raw})
        forged = {
            **row,
            "excerpt": "Fabricated supporting theorem quotation.",
            "excerpt_sha256": hashlib.sha256(
                b"Fabricated supporting theorem quotation."
            ).hexdigest(),
        }
        assert scholarly_references._exact_saved_metadata(path, session_id, forged) is None


def test_explicit_arxiv_metadata_does_not_invent_journal() -> None:
    doc = (
        _document()
        .replace(
            '<meta name="citation_journal_title" content="Synthetic Journal">',
            '<meta name="citation_arxiv_id" content="2412.01234v2">',
        )
        .replace('<meta name="citation_doi" content="10.1234/synthetic">', "")
    )
    metadata = scholarly_metadata.extract_html(doc, "https://arxiv.org/abs/2412.01234v2")
    assert metadata is not None
    assert metadata["venue"] == "arXiv preprint"
    assert metadata["locator"] == "https://arxiv.org/abs/2412.01234v2"
    assert scholarly_metadata.extract_html(doc, "https://example.org/paper") is None
    assert scholarly_metadata.extract_html(doc, "https://arxiv.org/abs/2412.01234v1") is None
    assert scholarly_metadata.extract_html(doc, "https://arxiv.org/abs/2412.09999v2") is None
    assert scholarly_metadata.extract_html(doc, "https://arxiv.org/abs/2412.01234") is None
    assert scholarly_metadata.extract_html(doc, "https://arxiv.org/search/2412.01234v2") is None
    unversioned = doc.replace("2412.01234v2", "2412.01234")
    metadata = scholarly_metadata.extract_html(unversioned, "https://arxiv.org/abs/2412.01234v2")
    assert metadata is not None
    assert metadata["locator"] == "https://arxiv.org/abs/2412.01234v2"


def test_exact_theorem_names_never_match_substrings() -> None:
    package = _package()
    claim = _claim("source-1")
    claim["statement"] = "Ax’s differential theorem is needed."
    claim["scholarly_dependencies"][0]["name"] = "Ax"
    audit, _ = scholarly_references.resolve([claim], package)
    assert any(
        row["name"] == "Ax’s differential theorem" and row["status"] == "unresolved"
        for row in audit
    )
    claim["statement"] = "The first step uses the Example theorem."
    claim["scholarly_dependencies"][0]["name"] = "Example theorem"
    draft = {
        "claims": [claim],
        "sections": [
            {
                "paragraphs": ["Ax’s differential theorem is needed."],
                "claim_ids": ["C1"],
            }
        ],
    }
    audit, _ = scholarly_references.resolve_draft(draft, package)
    assert any(
        row["name"] == "Ax’s differential theorem" and row["status"] == "unresolved"
        for row in audit
    )
    assert not scholarly_references.exact_named_result("Ax", "Ax’s differential theorem")
    assert not scholarly_references.exact_named_result("Hermite", "Hermite–Lindemann theorem")
    assert scholarly_references.exact_named_result(
        "Ax's differential theorem", "Ax’s differential theorem is needed."
    )
    assert scholarly_references.exact_named_result(
        "Hermite-Lindemann theorem", "Hermite–Lindemann theorem applies."
    )


def test_versioned_optional_and_pdf_receipt_paths() -> None:
    sm = research_supplied_evidence
    session_id = "11111111-1111-4111-8111-111111111111"
    with TemporaryDirectory() as temporary:
        path = str(Path(temporary) / "versioned-scholarly.sigma")
        initialize_project(Path(path), "Scholarly receipt paths", "Inspect a theorem.")
        url = "https://example.org/paper"
        optional_url = "https://example.org/optional"
        raw = _document().encode()
        link = project_evidence.add_link(path, url)
        descriptor = sm.source_descriptor(path, {"id": "uploaded-link:" + link["id"], "url": url})
        version_key = sm.source_version_key(descriptor)
        with patch.object(sm, "_fetch_url", return_value=(raw, "text/html", url)):
            row = sm.compile_entry(path, descriptor, session_id, version_key=version_key)
        assert row["status"] == "retrieved", row
        assert sm.verify_compiled_source(path, session_id, descriptor, row)
        assert scholarly_references._exact_saved_metadata(path, session_id, row) is not None
        with patch.object(research_sessions, "_read", return_value={"id": session_id}):
            optional = sm.acquire_external_evidence(
                path,
                session_id,
                optional_url,
                port=research_sessions._evidence_io_port(),
                query="synthetic theorem",
                approved_urls=frozenset({optional_url}),
                attempt_limit=1,
                transport=lambda url: (raw, "text/html", url),
            )
        assert optional["status"] == "available", optional
        optional_row = optional["sources"][0]
        assert (
            scholarly_references._exact_saved_metadata(path, session_id, optional_row) is not None
        )
        with patch.object(
            project_evidence, "_extract", return_value=(1, "Synthetic theorem in PDF.", False)
        ):
            pdf = project_evidence.add_evidence(path, "paper.pdf", b"%PDF-1.7 fixture")
            pdf_descriptor = sm.source_descriptor(
                path, {"id": "uploaded-pdf:" + pdf["id"], "sha256": pdf["sha256"]}
            )
            pdf_row = sm.compile_entry(
                path,
                pdf_descriptor,
                session_id,
                version_key=sm.source_version_key(pdf_descriptor),
            )
        assert pdf_row["status"] == "retrieved", pdf_row
        assert scholarly_references._exact_saved_metadata(path, session_id, pdf_row) is None
        session = {
            "id": session_id,
            "supplied_evidence_compilation": {
                "status": "completed",
                "sources": [row, pdf_row],
            },
            "optional_external_evidence": [optional_row],
        }
        sources = papers._paper_source_material(path, [session])
        scholarly_references.freeze_sources(path, sources, [session])
        package = {"sources": sources}
        catalog = scholarly_references.catalog(package)
        assert len(catalog) == 2
        assert descriptor["id"] in catalog
        assert pdf_descriptor["id"] not in catalog
        external_ref = next(ref for ref in catalog if ref.startswith("external:"))
        assert scholarly_references.resolve([_claim(external_ref)], package)[1]
        assert (
            scholarly_references._exact_saved_metadata(
                path, session_id, {**optional_row, "excerpt": "Forged optional extract."}
            )
            is None
        )
        assert (
            scholarly_references._exact_saved_metadata(
                path, session_id, {**row, "source_version_key": "f" * 64}
            )
            is None
        )


def test_reader_citations_for_saved_documents_and_exact_pdf_passages() -> None:
    text = "[PDF page 1]\nBackground.\n\n[PDF page 2]\nThe arrangement is limited to supplies."
    data = {
        "status": "retrieved",
        "content_sha256": "a" * 64,
        "excerpt": text,
        "excerpt_sha256": hashlib.sha256(text.encode()).hexdigest(),
        "filename": "Official arrangement.pdf",
    }
    url = "https://example.org/official-statement"
    external = {
        **data,
        "id": "external:" + hashlib.sha256(url.encode()).hexdigest(),
        "url": url,
        "resolved_url": url,
        "content_sha256": "b" * 64,
        "content_type": "application/pdf",
        "pages": 2,
    }
    html_url = "https://example.org/html?token=private#secret"
    html = {
        **external,
        "id": "external:" + hashlib.sha256(html_url.encode()).hexdigest(),
        "url": html_url,
        "resolved_url": html_url,
        "content_sha256": "c" * 64,
        "content_type": "text/html",
    }
    legacy = {**html, "sha256": html["content_sha256"]}
    del legacy["content_sha256"]
    sources = [
        {"id": "pdf", "kind": "uploaded_pdf", "data": data},
        {
            "id": "unread",
            "kind": "uploaded_pdf",
            "data": data,
            "source_material_scope": {"disposition": "current_unread"},
        },
        {"id": "bad", "kind": "uploaded_pdf", "data": dict(data, excerpt="Invented")},
        {"id": "internal", "kind": "artifact", "data": data},
    ]
    paper_source_citations.freeze_optional_sources(
        sources, [{"id": "session", "optional_external_evidence": [external, html, legacy]}]
    )
    assert len(sources) == 6
    ref, html_ref = (source["id"] for source in sources[-2:])
    assert sources[-1]["kind"] == "external_source"
    assert sources[-1]["data"]["url"] == html_url
    assert paper_source_citations._public_url("https://example.org/doc#secret") == ""
    assert paper_source_citations._public_url("https://example.org/doc?token=private") == ""
    claim = {
        "id": "C1",
        "status": "established",
        "statement": "The document states “The arrangement is limited to supplies.”",
        "reasoning": "This quotation is retained in the exact saved document extract.",
        "evidence_refs": ["pdf", "unread", "bad", "internal", ref, html_ref],
    }
    draft = papers.PaperDraft.model_validate(
        {
            "title": "Document-linked policy analysis",
            "abstract": (
                "This analysis describes the exact statements in saved source material "
                "without claiming independent confirmation of those assertions."
            ),
            "abstract_claim_ids": [],
            "problem_framing": ["We distinguish statements from independently verified facts."],
            "problem_framing_claim_ids": [],
            "methods": ["We inspected the saved extracts."],
            "methods_claim_ids": [],
            "claims": [claim],
            "sections": [
                {
                    "heading": "Arrangement",
                    "paragraphs": [claim["statement"]],
                    "claim_ids": ["C1"],
                }
            ],
            "limitations": ["Independent verification remains unavailable."],
            "open_obligations": [],
            "conclusions": ["The available text describes an arrangement."],
            "conclusion_claim_ids": [],
            "validation_warnings": [],
        }
    )
    citations, bibliography = paper_source_citations.resolve(
        draft.model_dump(), {"sources": sources}, []
    )
    assert {row["source_ref"]: row["quoted_pdf_pages"] for row in citations} == {
        "pdf": [2],
        ref: [2],
        html_ref: [],
    }
    assert len(bibliography) == 3
    private = next(entry for entry in bibliography if entry["content_sha256"] == "c" * 64)
    assert private["locator"] == ""
    assert private["excerpt_sha256"] == html["excerpt_sha256"]
    tex = papers._tex(
        draft, [], "a" * 64, reader_citations=citations, reader_bibliography=bibliography
    )
    assert "Official arrangement.pdf" in tex
    assert url in tex
    assert "token=private" not in tex and "#secret" not in tex
    for entry in bibliography:
        command = r"\cite{" if entry is private else r"\cite[p. 2]{"
        assert command + entry["key"] + "}" in tex
        assert tex.count(r"\bibitem{" + entry["key"] + "}") == 1
    assert not papers._tex_static_diagnostics(tex)


def test_worked_examples_use_their_own_scholarly_claim_links() -> None:
    package = _package()
    supported = {**_claim("source-1"), "status": "established"}
    unrelated = {
        "id": "C2",
        "status": "conditional",
        "statement": "The calibration is restricted to the original sample.",
        "reasoning": "The example must not borrow a different claim's theorem citation.",
        "evidence_refs": ["source-2"],
    }
    draft = papers.PaperDraft.model_validate(
        {
            "title": "Scoped worked-example attribution",
            "abstract": (
                "This manuscript demonstrates distinct claim scopes within one section "
                "and the preservation of unresolved scholarly dependencies."
            ),
            "abstract_claim_ids": [],
            "problem_framing": ["We compare two independent illustrative arguments."],
            "problem_framing_claim_ids": [],
            "methods": ["Each example declares its own claim links."],
            "methods_claim_ids": [],
            "claims": [supported, unrelated],
            "sections": [
                {
                    "heading": "Two examples",
                    "paragraphs": ["The two examples address separate claims."],
                    "claim_ids": ["C1", "C2"],
                    "examples": [
                        {
                            "title": "Unlinked dependency",
                            "text": "The Example theorem is invoked in this calibration example.",
                            "claim_ids": ["C2"],
                        },
                        {
                            "title": "Linked dependency",
                            "text": "The Example theorem is invoked in this separate argument.",
                            "claim_ids": ["C1"],
                        },
                    ],
                }
            ],
            "limitations": ["The synthetic fixture does not independently verify applicability."],
            "open_obligations": [],
            "conclusions": ["Attribution follows the claims assigned to each example."],
            "conclusion_claim_ids": [],
            "validation_warnings": [],
        }
    )
    audit, bibliography = scholarly_references.resolve_draft(draft.model_dump(), package)
    assert len(bibliography) == 1
    assert any(
        row.get("location") == "Section 1, example 1"
        and row["name"] == "Example theorem"
        and row["status"] == "unresolved"
        for row in audit
    )
    assert not any(row.get("location") == "Section 1, example 2" for row in audit)
    tex = papers._tex(
        draft,
        [],
        "a" * 64,
        scholarly_audit=audit,
        scholarly_bibliography=bibliography,
    )
    command = r"\cite{" + bibliography[0]["key"] + "}"
    first = tex.split("Example: Unlinked dependency", 1)[1].split(r"\end{minipage}", 1)[0]
    second = tex.split("Example: Linked dependency", 1)[1].split(r"\end{minipage}", 1)[0]
    assert command not in first
    assert command in second
    assert "Section 1, example 1: Example theorem (unresolved scholarly citation)." in tex


def run() -> None:
    test_explicit_bibliographic_fields_and_exact_raw_identity()
    test_missing_conflicting_and_untrusted_metadata()
    test_dependency_identity_deduplication_and_invalid_claim_links()
    test_catalog_is_bounded_and_excludes_unread_or_fabricated_artifacts()
    test_receipt_to_paper_catalog_and_tex()
    test_explicit_arxiv_metadata_does_not_invent_journal()
    test_exact_theorem_names_never_match_substrings()
    test_versioned_optional_and_pdf_receipt_paths()
    test_reader_citations_for_saved_documents_and_exact_pdf_passages()
    test_worked_examples_use_their_own_scholarly_claim_links()
    print("Scholarly metadata, exact source receipts and bibliography regressions passed.")


if __name__ == "__main__":
    run()
