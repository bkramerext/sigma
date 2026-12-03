"""Provider-free scholarly metadata extraction and integrity controls."""

import hashlib

from sigma import scholarly_references


def _document(extra: str = "") -> str:
    return (
        '<html><head>'
        '<meta name="citation_title" content="Synthetic theorem">'
        '<meta name="citation_author" content="Example, Alice">'
        '<meta name="citation_author" content="Example, Bob">'
        '<meta name="citation_publication_date" content="2024/01/02">'
        '<meta name="citation_journal_title" content="Synthetic Journal">'
        '<meta name="citation_doi" content="10.1234/synthetic">'
        + extra
        + '</head><body>Exact synthetic theorem statement.</body></html>'
    )


def test_explicit_bibliographic_fields_and_exact_raw_identity() -> None:
    raw = _document().encode()
    url = "https://example.org/paper"
    excerpt = "Exact synthetic theorem statement."
    metadata = scholarly_references.extract_html(raw.decode(), url)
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
    assert scholarly_references.verified_metadata(row, raw) == metadata
    assert scholarly_references.verified_metadata(row, raw + b" ") is None
    assert scholarly_references.verified_metadata(dict(row, status="unavailable"), raw) is None
    assert scholarly_references.verified_metadata(dict(row, excerpt="forged"), raw) is None
    assert scholarly_references.verified_metadata(
        dict(row, scholarly_metadata=dict(metadata, year="2025")), raw
    ) is None


def test_missing_conflicting_and_untrusted_metadata() -> None:
    url = "https://example.org/paper"
    assert scholarly_references.extract_html("<p>A theorem by Alice.</p>", url) is None
    assert scholarly_references.extract_html(
        _document('<meta name="citation_title" content="Different title">'), url
    ) is None
    assert scholarly_references.extract_html(
        _document().replace('name="citation_journal_title"', 'name="irrelevant"'), url
    ) is None
    assert scholarly_references.extract_html(_document(), "file:///tmp/paper") is None


def _package() -> dict:
    excerpt = "Exact synthetic theorem statement."
    raw = _document().encode()
    url = "https://example.org/paper"
    metadata = scholarly_references.extract_html(raw.decode(), url)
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
    claim["statement"] = "We invoke Hermite–Lindemann and Ax’s differential theorem."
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
