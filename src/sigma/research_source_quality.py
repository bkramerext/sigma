"""Source extraction diagnostics and bounded, digest-bound passage access.

Readiness describes observable extraction quality, not truth or completeness
of the underlying document. No network, model, or mutable index is required.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from html.parser import HTMLParser
from typing import Any, Literal, TypedDict
from urllib.parse import urljoin, urlsplit

MAX_PASSAGE_CHARS = 1600
MAX_PASSAGES = 4
MAX_SOURCE_CHARS = 512_000
MAX_LINKS = 64
_SKIP = {"script", "style", "noscript", "svg", "nav", "header", "footer", "form", "title"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_DENIAL = re.compile(
    r"^(?:access denied|forbidden|403 forbidden|401 unauthorized|"
    r"please enable javascript|enable javascript to continue|"
    r"checking your browser|just a moment)[.!]?(?:\s|$)",
    re.IGNORECASE,
)


class Quality(TypedDict):
    state: Literal["adequate", "partial", "inadequate", "unknown"]
    reason: str


class HTMLShape(HTMLParser):
    """Record document structure separately from the existing readable-text parser."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.skipped: list[str] = []
        self.headings: list[str] = []
        self.anchor: str | None = None
        self.anchor_text: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.prose = False
        self.heading_text = False
        self.link_text = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP:
            self.skipped.append(tag)
        if self.skipped:
            return
        if tag in _HEADINGS:
            self.headings.append(tag)
        if tag == "a":
            self.anchor = dict(attrs).get("href") or ""
            self.anchor_text = []

    def handle_endtag(self, tag: str) -> None:
        if self.skipped:
            if tag == self.skipped[-1]:
                self.skipped.pop()
            return
        if tag in _HEADINGS and self.headings and tag == self.headings[-1]:
            self.headings.pop()
        if tag == "a" and self.anchor is not None:
            if self.anchor and len(self.links) < MAX_LINKS:
                label = " ".join(" ".join(self.anchor_text).split())[:200]
                self.links.append((self.anchor[:2048], label))
            self.anchor = None
            self.anchor_text = []

    def handle_data(self, data: str) -> None:
        if self.skipped or not any(char.isalnum() for char in data):
            return
        if self.anchor is not None:
            self.link_text = True
            self.anchor_text.append(data[:200])
        elif self.headings:
            self.heading_text = True
        else:
            self.prose = True


def html_shape(document: str) -> HTMLShape:
    shape = HTMLShape()
    shape.feed(document)
    shape.close()
    return shape


def assess_extraction(
    text: str | None, *, incomplete: bool = False, shape: HTMLShape | None = None
) -> Quality:
    if text is None:
        return {"state": "unknown", "reason": "not_inspected"}
    normalized = " ".join(text.split())
    if not normalized:
        return {"state": "inadequate", "reason": "no_extractable_text"}
    if _DENIAL.match(normalized) and len(normalized) <= 500:
        return {"state": "inadequate", "reason": "access_or_script_interstitial"}
    if shape is not None and not shape.prose:
        if shape.link_text:
            return {"state": "inadequate", "reason": "navigation_or_index_only"}
        if shape.heading_text:
            return {"state": "inadequate", "reason": "headings_only"}
    if incomplete:
        return {"state": "partial", "reason": "known_incomplete_extract"}
    # A one-line lemma, non-Latin passage or structured table can be useful.
    return {"state": "adequate", "reason": "no_known_extraction_defect"}


def source_readiness(sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Compact advisory read model; never mark legacy bytes newly inspected."""
    rows = []
    for source in sources:
        quality = source.get("extraction_quality")
        if not isinstance(quality, Mapping):
            quality = {"state": "unknown", "reason": "legacy_or_uninspected"}
        rows.append(
            {
                "id": source.get("id"),
                "retrieval_status": source.get("retrieval_status", "unknown"),
                "quality": quality.get("state", "unknown"),
                "reason": quality.get("reason"),
                "incomplete_extract": source.get("incomplete_extract"),
                "publication_date": source.get("publication_date"),
                "retrieved_at": source.get("retrieved_at"),
            }
        )
    return {
        "sources": rows,
        "material_gaps": [
            row["id"] for row in rows if row["quality"] != "adequate"
        ],
        "advisory_only": True,
    }


def _terms(value: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", value.casefold()))


def relevant_links(
    document: str, base_url: str, query: str, approved_urls: frozenset[str]
) -> list[str]:
    """Rank only explicitly approved link destinations; never crawl arbitrary URLs."""
    terms = _terms(query[:1000])
    ranked: list[tuple[int, str]] = []
    for href, label in html_shape(document).links:
        try:
            target = urljoin(base_url, href)
            parsed = urlsplit(target)
            if (
                target == base_url
                or target not in approved_urls
                or parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username is not None
                or parsed.password is not None
                or parsed.query
                or parsed.fragment
                or parsed.port not in {None, 443}
            ):
                continue
        except ValueError:
            continue
        score = len(terms & _terms(label))
        if score:
            ranked.append((-score, target))
    return list(dict.fromkeys(url for _, url in sorted(ranked)))[:MAX_PASSAGES]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def query_passages(source: Mapping[str, Any], query: str) -> list[dict[str, Any]]:
    """Return bounded exact spans, including surrounding text where available.

    Source record must be a verified saved extraction, not a URL pointer.
    Offsets are Unicode code-point offsets in the immutable saved extract.
    Publication/retrieval dates are copied only when recorded, never inferred.
    """
    text = source.get("excerpt")
    digest = source.get("excerpt_sha256")
    version = source.get("content_sha256") or source.get("sha256")
    source_id = source.get("id")
    quality = source.get("extraction_quality")
    if (
        source.get("status") != "retrieved"
        or not isinstance(text, str)
        or not text.strip()
        or len(text) > MAX_SOURCE_CHARS
        or not isinstance(digest, str)
        or _digest(text) != digest
        or not isinstance(version, str)
        or not re.fullmatch(r"[0-9a-f]{64}", version)
        or not isinstance(source_id, str)
        or not source_id
        or (isinstance(quality, Mapping) and quality.get("state") == "inadequate")
    ):
        return []
    terms = _terms(query[:1000])
    if not terms:
        return []
    # Stable non-overlapping index of the exact extract. Extend returned spans
    # with adjacent context without claiming unseen document content was read.
    candidates = []
    for start in range(0, len(text), MAX_PASSAGE_CHARS):
        stop = min(start + MAX_PASSAGE_CHARS, len(text))
        score = len(terms & _terms(text[start:stop]))
        if score:
            candidates.append((-score, start, stop))
    results = []
    for _, start, stop in sorted(candidates)[:MAX_PASSAGES]:
        context_start = max(0, start - 300)
        context_stop = min(len(text), stop + 300)
        identity = _digest(f"{source_id}:{version}:{digest}:{start}:{stop}")
        results.append(
            {
                "id": "passage:" + identity,
                "source_id": source_id,
                "content_sha256": version,
                "extract_sha256": digest,
                "start": start,
                "end": stop,
                "text": text[start:stop],
                "context_start": context_start,
                "context_end": context_stop,
                "context": text[context_start:context_stop],
                "publication_date": source.get("publication_date"),
                "retrieved_at": source.get("retrieved_at"),
                "source_incomplete": source.get("incomplete_extract"),
                "full_extract_available": True,
            }
        )
    return results
