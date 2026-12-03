"""Provider-free scholarly metadata extraction and integrity controls."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sigma import (
    papers,
    project_evidence,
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


def run() -> None:
    test_explicit_bibliographic_fields_and_exact_raw_identity()
    test_missing_conflicting_and_untrusted_metadata()
    test_dependency_identity_deduplication_and_invalid_claim_links()
    test_catalog_is_bounded_and_excludes_unread_or_fabricated_artifacts()
    test_receipt_to_paper_catalog_and_tex()
    test_explicit_arxiv_metadata_does_not_invent_journal()
    print("Scholarly metadata, exact source receipts and bibliography regressions passed.")


if __name__ == "__main__":
    run()
