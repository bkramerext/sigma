"""Scholarly metadata from inspected document bytes, never from model recall."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

MAX_VALUE = 500
MAX_AUTHORS = 100
_FIELDS = {
    "citation_title",
    "citation_author",
    "citation_publication_date",
    "citation_date",
    "citation_journal_title",
    "citation_conference_title",
    "citation_book_title",
    "citation_doi",
    "citation_arxiv_id",
    "citation_volume",
    "citation_issue",
    "citation_firstpage",
    "citation_lastpage",
}
_DOI = re.compile(r"10\.\d{4,9}/[^\s<>?#\\]+", re.IGNORECASE)
_ARXIV = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z.-]+/\d{7})(?:v[1-9]\d*)?", re.IGNORECASE)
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
        if name not in _FIELDS or not content or len(content) > MAX_VALUE:
            return
        values = self.values.setdefault(name, [])
        if content not in values and len(values) <= MAX_AUTHORS:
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
    matches = [_YEAR.match(date) for date in dates]
    if any(match is None for match in matches):
        return None
    years = {match.group() for match in matches if match is not None}
    venues = {one(key) for key in ("journal_title", "conference_title", "book_title") if one(key)}
    authors = values.get("citation_author", [])
    doi = one("doi")
    arxiv_id = one("arxiv_id")
    if arxiv_id:
        if parsed.hostname not in {"arxiv.org", "www.arxiv.org"}:
            return None
        if not _ARXIV.fullmatch(arxiv_id):
            return None
        match = re.fullmatch(r"/(?:abs|html)/(.+)", parsed.path)
        if match is None or not _ARXIV.fullmatch(match.group(1)):
            return None
        inspected_id = match.group(1)
        # An unversioned tag may identify the same paper as an explicit
        # versioned resolved URL. Never discard that inspected version.
        if arxiv_id != inspected_id and arxiv_id != re.sub(r"v[1-9]\d*$", "", inspected_id):
            return None
        arxiv_id = inspected_id
    if not venues and arxiv_id:
        venues.add("arXiv preprint")
    if (
        not one("title")
        or not authors
        or len(authors) > MAX_AUTHORS
        or sum(map(len, authors)) > 4000
        or len(years) != 1
        or len(venues) != 1
        or (doi and not _DOI.fullmatch(doi))
    ):
        return None
    # A URL with query credentials is not a suitable printed locator.
    if not doi and not arxiv_id and (parsed.query or parsed.fragment):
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
        "locator": (
            "https://arxiv.org/abs/" + arxiv_id
            if arxiv_id
            else "https://doi.org/" + doi
            if doi
            else resolved_url
        ),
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
        or row.get("excerpt_sha256") != hashlib.sha256(row["excerpt"].encode()).hexdigest()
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
