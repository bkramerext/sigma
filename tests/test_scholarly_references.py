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
