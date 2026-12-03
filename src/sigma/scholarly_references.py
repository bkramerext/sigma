"""Scholarly metadata from inspected document bytes, never from model recall."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

_MAX_VALUE = 500
_MAX_AUTHORS = 100
_FIELDS = {
    "citation_title",
    "citation_author",
    "citation_publication_date",
    "citation_date",
    "citation_journal_title",
    "citation_conference_title",
    "citation_book_title",
    "citation_doi",
    "citation_volume",
    "citation_issue",
    "citation_firstpage",
    "citation_lastpage",
}
_DOI = re.compile(r"10\.\d{4,9}/[^\s<>]+", re.IGNORECASE)
_YEAR = re.compile(r"(?:18|19|20)\d{2}(?=$|[-/ .])")


class _CitationMetadata(HTMLParser):
    """Accept explicit Highwire citation tags, not free-form page prose."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.values: dict[str, list[str]] = {}
        self.in_head = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "head":
            self.in_head = True
        if tag != "meta" or not self.in_head:
            return
        data = dict(attrs)
        name = (data.get("name") or "").casefold()
        content = " ".join((data.get("content") or "").split())
        if name not in _FIELDS or not content or len(content) > _MAX_VALUE:
            return
        values = self.values.setdefault(name, [])
        if content not in values and len(values) <= _MAX_AUTHORS:
            values.append(content)

    def handle_endtag(self, tag: str) -> None:
        if tag == "head":
            self.in_head = False


def extract_html(document: str, resolved_url: str) -> dict[str, Any] | None:
    """Return explicit, internally consistent bibliographic fields or no entry.

    Publisher-declared metadata identifies the inspected work, not proof
    that any particular scientific statement in it is true.
    """
    parser = _CitationMetadata()
    try:
        parser.feed(document)
        parsed = urlsplit(resolved_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username or parsed.password:
            return None
    except (ValueError, AssertionError):
        return None
    values = parser.values
    if any(len(v) != 1 for k, v in values.items() if k != "citation_author"):
        return None

    def one(name: str) -> str:
        return values.get("citation_" + name, [""])[0]

    dates = [one(key) for key in ("publication_date", "date") if one(key)]
    years = {_YEAR.match(date).group() for date in dates if _YEAR.match(date)}
    venues = {
        one(key)
        for key in ("journal_title", "conference_title", "book_title")
        if one(key)
    }
    authors = values.get("citation_author", [])
    doi = one("doi")
    if (
        not one("title")
        or not authors
        or len(authors) > _MAX_AUTHORS
        or len(years) != 1
        or len(venues) != 1
        or (doi and not _DOI.fullmatch(doi))
    ):
        return None
    # A URL with query credentials is not a suitable printed locator.
    if not doi and (parsed.query or parsed.fragment):
        return None
    return {
        "authors": authors,
        "title": one("title"),
        "year": next(iter(years)),
        "venue": next(iter(venues)),
        "volume": one("volume"),
        "issue": one("issue"),
        "first_page": one("firstpage"),
        "last_page": one("lastpage"),
        "locator": "https://doi.org/" + doi if doi else resolved_url,
        "metadata_origin": "inspected_html_citation_tags",
    }


def verified_metadata(row: Mapping[str, Any], raw: bytes) -> dict[str, Any] | None:
    """Re-derive metadata from the exact saved bytes; reject forged receipts."""
    if (
        row.get("status") != "retrieved"
        or row.get("content_type") != "text/html"
        or row.get("retracted")
        or row.get("retracted_by_artifact_ids")
        or row.get("content_sha256") != hashlib.sha256(raw).hexdigest()
        or not isinstance(row.get("excerpt"), str)
        or row.get("excerpt_sha256")
        != hashlib.sha256(row["excerpt"].encode()).hexdigest()
        or not isinstance(row.get("resolved_url"), str)
    ):
        return None
    try:
        metadata = extract_html(raw.decode("utf-8"), row["resolved_url"])
    except UnicodeError:
        return None
    if row.get("scholarly_metadata") is not None and row["scholarly_metadata"] != metadata:
        return None
    return metadata
