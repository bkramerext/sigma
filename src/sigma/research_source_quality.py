"""Source extraction diagnostics and bounded, digest-bound passage access.

Readiness describes observable extraction quality, not truth or completeness
of the underlying document. No network, model, or mutable index is required.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from html.parser import HTMLParser
from typing import Any, Literal, TypedDict
from urllib.parse import urljoin, urlsplit

from sigma import research_source_versions

MAX_PASSAGE_CHARS = 1600
MAX_PASSAGES = 4
MAX_SOURCE_CHARS = 512_000
MAX_LINKS = 64
_SKIP = {"script", "style", "noscript", "svg", "nav", "header", "footer", "form", "title"}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_DENIAL_LABEL = re.compile(
    r"^(?:access denied|forbidden|403(?: forbidden)?|401(?: unauthorized)?|"
    r"please enable javascript|enable javascript to continue|checking your browser|"
    r"just a moment|request blocked|authentication required)[.!…]*$",
    re.IGNORECASE,
)
_COMMON_TERMS = frozenset(
    {
        "about",
        "after",
        "also",
        "among",
        "analysis",
        "approach",
        "based",
        "before",
        "being",
        "between",
        "could",
        "document",
        "evidence",
        "first",
        "found",
        "from",
        "general",
        "guidance",
        "have",
        "here",
        "into",
        "more",
        "method",
        "methods",
        "methodology",
        "other",
        "paper",
        "problem",
        "project",
        "reference",
        "research",
        "results",
        "should",
        "source",
        "study",
        "than",
        "that",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "under",
        "using",
        "very",
        "what",
        "when",
        "where",
        "which",
        "while",
        "will",
        "with",
        "would",
        "your",
    }
)


class Quality(TypedDict):
    state: Literal["adequate", "partial", "inadequate", "unknown"]
    reason: str


class HTMLShape(HTMLParser):
    """Record document structure separately from the existing readable-text parser."""

    def __init__(self, *, include_noscript: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.skip_tags = _SKIP - {"noscript"} if include_noscript else _SKIP
        self.denial_labels: list[str] = []
        self.label_parts: list[str] = []
        self.label_tag: str | None = None
        self.skipped: list[str] = []
        self.headings: list[str] = []
        self.anchor: str | None = None
        self.anchor_text: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.prose = False
        self.heading_text = False
        self.link_text = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"title", "h1", "h2"} and self.label_tag is None:
            self.label_tag = tag
            self.label_parts = []
        if tag in self.skip_tags:
            self.skipped.append(tag)
        if tag == "a" and not any(
            item in {"script", "style", "form", "svg"} for item in self.skipped
        ):
            self.anchor = dict(attrs).get("href") or ""
            self.anchor_text = []
        if self.skipped:
            return
        if tag in _HEADINGS:
            self.headings.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag == self.label_tag:
            label = " ".join(" ".join(self.label_parts).split())
            if _DENIAL_LABEL.fullmatch(label) and len(self.denial_labels) < 4:
                self.denial_labels.append(label)
            self.label_tag = None
        if tag == "a" and self.anchor is not None:
            if self.anchor and len(self.links) < MAX_LINKS:
                label = " ".join(" ".join(self.anchor_text).split())[:200]
                self.links.append((self.anchor[:2048], label))
            self.anchor = None
            self.anchor_text = []
        if self.skipped:
            if tag == self.skipped[-1]:
                self.skipped.pop()
            return
        if tag in _HEADINGS and self.headings and tag == self.headings[-1]:
            self.headings.pop()

    def handle_data(self, data: str) -> None:
        if self.label_tag is not None and len(self.label_parts) < 8:
            self.label_parts.append(data[:200])
        if not any(char.isalnum() for char in data):
            return
        if self.anchor is not None:
            if not self.skipped:
                self.link_text = True
            if len(self.anchor_text) < 8:
                self.anchor_text.append(data[:200])
        elif self.skipped:
            return
        elif self.headings:
            self.heading_text = True
        else:
            self.prose = True


def html_shape(document: str, *, include_noscript: bool = False) -> HTMLShape:
    shape = HTMLShape(include_noscript=include_noscript)
    shape.feed(document)
    shape.close()
    return shape


def assess_extraction(
    text: str | None, *, incomplete: bool = False, shape: HTMLShape | None = None
) -> Quality:
    if text is None:
        return {"state": "unknown", "reason": "not_inspected"}
    normalized = " ".join(text.split())
    if shape is not None and shape.denial_labels:
        return {"state": "inadequate", "reason": "access_or_script_interstitial"}
    if not normalized:
        reason = (
            "navigation_or_index_only"
            if shape is not None and shape.links
            else "no_extractable_text"
        )
        return {"state": "inadequate", "reason": reason}
    if _DENIAL_LABEL.fullmatch(normalized):
        return {"state": "inadequate", "reason": "access_or_script_interstitial"}
    if shape is not None and not shape.prose:
        if shape.link_text:
            return {"state": "inadequate", "reason": "navigation_or_index_only"}
        if shape.heading_text:
            return {"state": "inadequate", "reason": "headings_only"}
        return {"state": "inadequate", "reason": "non_content_html_shell"}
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
        ready = (
            quality.get("state") == "adequate"
            and source.get("status") != "unavailable"
            and source.get("retrieval_status") != "unavailable"
            and source.get("incomplete_extract") is not True
        )
        rows.append(
            {
                "id": source.get("id"),
                "retrieval_status": source.get("retrieval_status", "unknown"),
                "acquisition_failure_reason": _acquisition_failure_cause(source.get("reason")),
                "evidence_ready": ready,
                "quality": quality.get("state", "unknown"),
                "reason": quality.get("reason"),
                "incomplete_extract": source.get("incomplete_extract"),
                "publication_date": source.get("publication_date"),
                "retrieved_at": source.get("retrieved_at"),
                "content_sha256": source.get("content_sha256") or source.get("sha256"),
                "excerpt_sha256": source.get("excerpt_sha256"),
                "inspected_passages": None,
            }
        )
    gaps = [row["id"] for row in rows if not row["evidence_ready"]]
    return {
        "sources": rows,
        "ready_count": len(rows) - len(gaps),
        "gap_count": len(gaps),
        "material_gaps": gaps,
        "status": "advisory_gaps"
        if gaps
        else "no_known_gaps"
        if rows
        else "no_external_prerequisite_declared",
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


def _source_usable(source: Mapping[str, Any]) -> bool:
    text = source.get("excerpt")
    digest = source.get("excerpt_sha256")
    version = source.get("content_sha256") or source.get("sha256")
    source_id = source.get("id")
    quality = source.get("extraction_quality")
    return bool(
        source.get("status") == "retrieved"
        and isinstance(text, str)
        and text.strip()
        and len(text) <= MAX_SOURCE_CHARS
        and isinstance(digest, str)
        and _digest(text) == digest
        and isinstance(version, str)
        and re.fullmatch(r"[0-9a-f]{64}", version)
        and isinstance(source_id, str)
        and source_id
        and not source.get("retracted")
        and not source.get("retracted_by_artifact_ids")
        and not (isinstance(quality, Mapping) and quality.get("state") == "inadequate")
    )


def _frozen_rows(
    record: Mapping[str, Any], *, historical_context: Mapping[str, Any] | None = None
) -> list[Mapping[str, Any]]:
    sources = (
        research_source_versions.current_rows(record)
        if historical_context is None
        else research_source_versions.as_of_rows(record, historical_context)
    )
    if (
        historical_context is not None
        and research_source_versions.FIELD in record
        and not research_source_versions.valid_historical_reference(record, historical_context)
    ):
        return []
    if sources is None:
        stage = record.get("supplied_evidence_compilation")
        sources = stage.get("sources") if isinstance(stage, Mapping) else None
        if not isinstance(sources, list):
            sources = record.get("uploaded_project_evidence", [])
    optional = record.get("optional_external_evidence", [])
    # Retired mandatory URLs must not regain current authority through a
    # previously acquired optional alias. Historical audit reads are separate.
    if historical_context is None and research_source_versions.FIELD in record:
        if research_source_versions.wire_reference(record) is None:
            return []
        active_urls = {
            url
            for row in sources
            for url in (row.get("url"), row.get("resolved_url"))
            if isinstance(url, str)
        }
        history = research_source_versions.historical_rows(record)
        retired_urls = {
            url
            for row in history
            for url in (row.get("url"), row.get("resolved_url"))
            if isinstance(url, str) and url not in active_urls
        }

        # A redirect alias is the same retired content, not fresh evidence.
        # Match the alias AND raw digest, rather than banning a URL that can
        # independently serve genuinely changed content.
        def alias_versions(rows: list[dict[str, Any]]) -> set[tuple[str, str]]:
            return {
                (url, digest)
                for row in rows
                for url in (row.get("url"), row.get("resolved_url"))
                if isinstance(url, str) and isinstance(digest := row.get("content_sha256"), str)
            }

        retired_versions = alias_versions(history) - alias_versions(sources)
        if isinstance(optional, list):
            optional = [
                row
                for row in optional
                if isinstance(row, Mapping)
                and not any(
                    row.get(key) in retired_urls
                    for key in ("url", "resolved_url", "acquisition_parent_url")
                    if isinstance(row.get(key), str)
                )
                and not any(
                    (row.get(key), row.get("content_sha256")) in retired_versions
                    for key in ("url", "resolved_url", "acquisition_parent_url")
                    if isinstance(row.get(key), str) and isinstance(row.get("content_sha256"), str)
                )
            ]
    sources = sources if isinstance(sources, list) else []
    optional = optional if isinstance(optional, list) else []
    return [row for row in [*sources, *optional] if isinstance(row, Mapping)]


def _source_key(source: Mapping[str, Any]) -> tuple[Any, Any, Any]:
    return (
        source.get("id"),
        source.get("content_sha256") or source.get("sha256"),
        source.get("excerpt_sha256"),
    )


def _trusted_sources(
    record: Mapping[str, Any], *, historical_context: Mapping[str, Any] | None = None
) -> tuple[list[Mapping[str, Any]], int]:
    """Reject inconsistent same-version records and explicit source retractions."""
    rows = _frozen_rows(record, historical_context=historical_context)
    valid: dict[tuple[Any, Any, Any], Mapping[str, Any]] = {}
    denied: set[tuple[Any, Any, Any]] = set()
    unusable = 0
    retracted_versions = {
        (row.get("id"), row.get("content_sha256") or row.get("sha256"))
        for row in rows
        if isinstance(row.get("id"), str)
        and isinstance(row.get("content_sha256") or row.get("sha256"), str)
        and (row.get("retracted") or row.get("retracted_by_artifact_ids"))
    }
    for row in rows:
        key = _source_key(row)
        if any(not isinstance(value, str) for value in key):
            unusable += 1
            continue
        if key[:2] in retracted_versions or not _source_usable(row):
            denied.add(key)
            unusable += 1
            continue
        if key in valid and valid[key] != row:
            denied.add(key)
            unusable += 1
        else:
            valid[key] = row
    return [row for key, row in valid.items() if key not in denied], unusable


def query_passages(
    source: Mapping[str, Any], query: str, *, fallback_first: bool = False
) -> list[dict[str, Any]]:
    """Return bounded exact spans in a saved source; no network access.

    Offsets are Unicode code points. Dates are recorded values, never inferred.
    """
    if not _source_usable(source):
        return []
    text = source["excerpt"]
    terms = _terms(query[:1000])
    if not terms and not fallback_first:
        return []
    # Stable non-overlapping index of the exact extract. Extend returned spans
    # with adjacent context without claiming unseen document content was read.
    candidates = []
    for start in range(0, len(text), MAX_PASSAGE_CHARS):
        stop = min(start + MAX_PASSAGE_CHARS, len(text))
        score = len(terms & _terms(text[start:stop]))
        if score:
            candidates.append((-score, start, stop))
    if not candidates and fallback_first:
        candidates.append((0, 0, min(len(text), MAX_PASSAGE_CHARS)))
    return [
        _saved_span(source, start, stop) for _, start, stop in sorted(candidates)[:MAX_PASSAGES]
    ]


def _saved_span(source: Mapping[str, Any], start: int, stop: int) -> dict[str, Any]:
    text = source["excerpt"]
    digest = source["excerpt_sha256"]
    version = source.get("content_sha256") or source["sha256"]
    source_id = source["id"]
    context_start = max(0, start - 300)
    context_stop = min(len(text), stop + 300)
    identity = _digest(f"{source_id}:{version}:{digest}:{start}:{stop}")
    return {
        "id": "passage:" + identity,
        "source_id": source_id,
        "content_sha256": version,
        "extract_sha256": digest,
        "start": start,
        "end": stop,
        "text": text[start:stop],
        "passage_sha256": _digest(text[start:stop]),
        "context_start": context_start,
        "context_end": context_stop,
        "context": text[context_start:context_stop],
        "context_sha256": _digest(text[context_start:context_stop]),
        "publication_date": source.get("publication_date"),
        "retrieved_at": source.get("retrieved_at"),
        "source_incomplete": source.get("incomplete_extract"),
        "full_extract_available": True,
        "document_remainder_status": _remainder_status(source),
    }


def _remainder_status(source: Mapping[str, Any]) -> str:
    if source.get("incomplete_extract") is True:
        return "unavailable_in_saved_extract"
    if source.get("incomplete_extract") is False:
        return "no_known_extraction_truncation"
    return "unknown"


def _extract_request(
    rows: list[Mapping[str, Any]], query: str, limit: int, byte_limit: int
) -> dict[str, Any]:
    """Explicit exact-version chunk access; never retrieve the missing remainder."""
    result: dict[str, Any] = {
        "status": "inaccessible",
        "passages": [],
        "omitted_count": 0,
        "unusable_source_count": 0,
    }
    try:
        identifier, version, digest, offset_text = query.removeprefix("source-extract:").rsplit(
            ":", 3
        )
        if not re.fullmatch(r"[0-9]{1,6}", offset_text):
            return result
        offset = int(offset_text)
        if offset % MAX_PASSAGE_CHARS:
            return result
    except ValueError:
        return result
    for source in rows:
        if _source_key(source) != (identifier, version, digest):
            continue
        length = len(source["excerpt"])
        stop = min(offset + MAX_PASSAGE_CHARS, length)
        result["source_access"] = {
            "source_id": identifier,
            "content_sha256": version,
            "extract_sha256": digest,
            "saved_extract_chars": length,
            "document_remainder_status": _remainder_status(source),
            "next_extract_offset": stop if stop < length else None,
        }
        if offset >= length:
            return result
        passage = _saved_span(source, offset, stop)
        size = len(json.dumps([passage], ensure_ascii=False, separators=(",", ":")).encode())
        if limit < 1 or size > min(max(0, byte_limit), 32000):
            result.update(status="omitted", omitted_count=1)
        else:
            result.update(status="available", passages=[passage])
        return result
    return result


def focused_source_target(target: str) -> tuple[str, str] | None:
    """Decode a bounded source selector, never a grant of network authority."""
    if not target.startswith("source-query:") or len(target) > 256:
        return None
    url, separator, focus = target.removeprefix("source-query:").partition(" | ")
    if (
        not separator
        or not url.startswith("https://")
        or any(character.isspace() for character in url)
        or not focus.strip()
        or " | " in focus
        or any(ord(character) < 32 for character in target)
    ):
        return None
    return url, focus.strip()


def lookup_saved_passages(
    record: Mapping[str, Any], *, query: str, limit: int = 4, byte_limit: int = 12000
) -> dict[str, Any]:
    """Lookup only this record's frozen sources, never perform network I/O."""
    rows, unusable = _trusted_sources(record)
    if query.startswith("source-extract:"):
        return _extract_request(rows, query, limit, byte_limit)
    # An explicit URL request names a frozen source, not lexical search terms
    # taken from its domain. Follow only previously recorded parent provenance.
    focused = focused_source_target(query)
    if query.startswith("source-query:") and focused is None:
        return {
            "status": "missing",
            "passages": [],
            "omitted_count": 0,
            "unusable_source_count": unusable,
        }
    url_target = query.startswith(("https://", "http://")) or focused is not None
    if url_target:
        url = focused[0] if focused is not None else query
        rows = [
            row
            for row in rows
            if url in (row.get("url"), row.get("resolved_url"), row.get("acquisition_parent_url"))
        ]
        query = (
            focused[1]
            if focused is not None
            else str(record.get("current_question") or record.get("problem") or "")
        )
    if not rows:
        return {
            "status": "inaccessible" if unusable else "missing",
            "passages": [],
            "omitted_count": 0,
            "unusable_source_count": unusable,
        }
    candidates: dict[str, dict[str, Any]] = {}
    conflicts: set[str] = set()
    for row in rows:
        for passage in query_passages(row, query, fallback_first=url_target and focused is None):
            identifier = passage["id"]
            if identifier in candidates and candidates[identifier] != passage:
                conflicts.add(identifier)
            candidates[identifier] = passage
    for identifier in conflicts:
        candidates.pop(identifier, None)
    if not candidates:
        status = "inaccessible" if conflicts or unusable else "missing"
        return {
            "status": status,
            "passages": [],
            "omitted_count": len(conflicts),
            "unusable_source_count": unusable,
        }
    terms = _terms(query[:1000])
    ranked = sorted(
        candidates.values(),
        key=lambda row: (-len(terms & _terms(row["text"])), row["id"]),
    )
    selected: list[dict[str, Any]] = []
    cap = min(max(0, byte_limit), 32000)
    for row in ranked:
        if len(selected) >= min(max(0, limit), MAX_PASSAGES):
            break
        encoded = json.dumps([*selected, row], ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) <= cap:
            selected.append(row)
    return {
        "status": "available" if selected else "omitted",
        "passages": selected,
        "omitted_count": len(ranked) - len(selected) + len(conflicts),
        "unusable_source_count": unusable,
    }


def valid_passage(row: Any) -> bool:
    """Validate a supplied exact-span representation, not its scientific truth."""
    if not isinstance(row, Mapping):
        return False
    strings = (
        "id",
        "source_id",
        "content_sha256",
        "extract_sha256",
        "text",
        "passage_sha256",
        "context",
        "context_sha256",
    )
    if any(not isinstance(row.get(key), str) or not row[key] for key in strings):
        return False
    if any(
        not re.fullmatch(r"[0-9a-f]{64}", row[key])
        for key in ("content_sha256", "extract_sha256", "passage_sha256", "context_sha256")
    ):
        return False
    keys = ("start", "end", "context_start", "context_end")
    if any(type(row.get(key)) is not int for key in keys):
        return False
    start, end, left, right = (row[key] for key in keys)
    if not 0 <= left <= start < end <= right <= MAX_SOURCE_CHARS:
        return False
    text, context = row["text"], row["context"]
    return bool(
        end - start == len(text) <= MAX_PASSAGE_CHARS
        and right - left == len(context) <= MAX_PASSAGE_CHARS + 600
        and context[start - left : end - left] == text
        and _digest(text) == row["passage_sha256"]
        and _digest(context) == row["context_sha256"]
        and row["id"]
        == "passage:"
        + _digest(
            f"{row['source_id']}:{row['content_sha256']}:{row['extract_sha256']}:{start}:{end}"
        )
    )


def passage_permissions(
    context: Mapping[str, Any],
    *,
    record: Mapping[str, Any] | None = None,
    historical: bool = False,
) -> set[str]:
    """Authorize only final-wire passages matching independent server-side originals.

    A supplied row's own hashes are not authentication. The caller must pass
    the trusted frozen session record, never the model output or its own copy
    of the passage rows. No grant on absent provenance.
    """
    rows = context.get("retrieved_source_passages")
    if not isinstance(rows, list) or record is None:
        return set()
    if not historical and research_source_versions.FIELD in record:
        reference = research_source_versions.wire_reference(record)
        if reference is None or context.get(research_source_versions.WIRE_FIELD) != reference:
            return set()
    sources, _ = _trusted_sources(record, historical_context=context if historical else None)
    by_key = {_source_key(source): source for source in sources}
    accepted: dict[str, Any] = {}
    denied: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("id"), str):
            continue
        identifier = row["id"]
        if not isinstance(row.get("text"), str) or not isinstance(row.get("context"), str):
            # Exact wire aliases are representation only; expand on a copy,
            # then independently validate hashes, coordinates and saved source.
            from importlib import import_module
            from importlib.util import find_spec

            if find_spec("sigma.research_context_access") is None:
                denied.add(identifier)
                continue
            resolve = import_module("sigma.research_context_access").resolve_dispatch_source_excerpt
            row = {
                **row,
                "text": resolve(dict(context), row.get("text")),
                "context": resolve(dict(context), row.get("context")),
            }
        if not valid_passage(row) or (identifier in accepted and accepted[identifier] != row):
            denied.add(identifier)
            continue
        source = by_key.get((row["source_id"], row["content_sha256"], row["extract_sha256"]))
        if source is None:
            denied.add(identifier)
            continue
        text = source["excerpt"]
        start, end = row["start"], row["end"]
        left, right = row["context_start"], row["context_end"]
        if (
            right > len(text)
            or start % MAX_PASSAGE_CHARS != 0
            or end != min(start + MAX_PASSAGE_CHARS, len(text))
            or left != max(0, start - 300)
            or right != min(len(text), end + 300)
            or row.get("full_extract_available") is not True
            or text[start:end] != row["text"]
            or text[left:right] != row["context"]
            or row.get("publication_date") != source.get("publication_date")
            or row.get("retrieved_at") != source.get("retrieved_at")
            or row.get("source_incomplete") != source.get("incomplete_extract")
            or (
                "document_remainder_status" in row
                and row["document_remainder_status"] != _remainder_status(source)
            )
        ):
            denied.add(identifier)
            continue
        accepted[identifier] = row
    return set(accepted) - denied


def claim_basis(
    step: Mapping[str, Any],
    context: Mapping[str, Any],
    *,
    record: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Record validated citations separately from epistemic status and inspection."""
    ids = step.get("basis_passage_ids", [])
    if (
        not isinstance(ids, list)
        or len(ids) > MAX_PASSAGES
        or any(not isinstance(item, str) for item in ids)
    ):
        raise ValueError("invalid_passage_citations")
    if len(ids) != len(set(ids)) or not set(ids) <= passage_permissions(context, record=record):
        raise ValueError("passage_citation_not_supplied")
    claimed = step.get("claimed_inspected_passage_ids", [])
    if (
        not isinstance(claimed, list)
        or len(claimed) > MAX_PASSAGES
        or any(not isinstance(item, str) for item in claimed)
        or len(claimed) != len(set(claimed))
        or not set(claimed) <= set(ids)
    ):
        raise ValueError("claimed_inspection_not_cited_and_supplied")
    epistemic = step.get("epistemic_status")
    if not isinstance(epistemic, str):
        epistemic = ""
    classification = {
        "deduction": "deductive",
        "assumption": "assumption",
        "computation": "computational",
        "conjecture": "speculative",
    }.get(epistemic, "unverified")
    return {
        "epistemic_basis": classification,
        "cited_passage_ids": ids,
        "evidence_relation": "validated_passage_citation" if ids else "no_passage_citation",
        "claimed_inspected_passage_ids": claimed,
        "inspection_status": "model_reported" if claimed else "unknown",
        "independently_verified": False,
    }


def read_saved_extract(
    record: Mapping[str, Any],
    *,
    source_id: str,
    content_sha256: str,
    extract_sha256: str,
    historical_context: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return an exact extract; historical_context must be a verified saved wire."""
    sources, _ = _trusted_sources(record, historical_context=historical_context)
    for source in sources:
        if _source_key(source) == (source_id, content_sha256, extract_sha256):
            return {
                "status": "available",
                "source_id": source_id,
                "content_sha256": content_sha256,
                "extract_sha256": extract_sha256,
                "excerpt": source["excerpt"],
                "source_incomplete": source.get("incomplete_extract"),
                "document_remainder_status": _remainder_status(source),
                "saved_extract_chars": len(source["excerpt"]),
                "retrieved_at": source.get("retrieved_at"),
                "publication_date": source.get("publication_date"),
            }
    return {"status": "inaccessible"}


def evidence_gap_advisory(record: Mapping[str, Any]) -> dict[str, Any]:
    """Advisory evidence readiness, separate from mandatory premise integrity."""
    stage = record.get("supplied_evidence_compilation")
    mandatory = stage.get("sources") if isinstance(stage, Mapping) else None
    if not isinstance(mandatory, list):
        mandatory = record.get("uploaded_project_evidence", [])
    optional = record.get("optional_external_evidence", [])
    mandatory = mandatory if isinstance(mandatory, list) else []
    optional = optional if isinstance(optional, list) else []
    return {
        "mandatory": source_readiness([row for row in mandatory if isinstance(row, dict)]),
        "optional": source_readiness([row for row in optional if isinstance(row, dict)]),
        "advisory_only": True,
        "note": (
            "Extraction adequacy is not truth or completeness. Optional gaps do not "
            "block exploratory or deductive research; mandatory premise checks remain separate."
        ),
    }


def rank_method_sources(sources: list[dict[str, Any]], query: str) -> None:
    """Annotate new session copies; retain every original source and snapshot."""
    terms = {word for word in _terms(query[:16000]) - _COMMON_TERMS if len(word) > 3}
    versions: dict[str, set[tuple[Any, Any]]] = {}
    for row in sources:
        retrieval = row.get("retrieval")
        url = row.get("url")
        if isinstance(url, str) and isinstance(retrieval, Mapping):
            version = retrieval.get("content_sha256")
            digest = retrieval.get("excerpt_sha256")
            if isinstance(version, str) and isinstance(digest, str):
                versions.setdefault(url, set()).add((version, digest))
    candidates = []
    for index, row in enumerate(sources):
        retrieval = row.get("retrieval")
        if not isinstance(retrieval, Mapping) or retrieval.get("status") != "retrieved":
            row["method_candidate"] = "unavailable"
            continue
        quality = retrieval.get("extraction_quality")
        url = row.get("url")
        if isinstance(url, str) and len(versions.get(url, set())) > 1:
            row["method_candidate"] = "conflicting_versions"
            continue
        if isinstance(quality, Mapping) and quality.get("state") == "inadequate":
            row["method_candidate"] = "unavailable"
            continue
        words = _terms(
            " ".join(
                str(value or "")
                for value in (row.get("title"), row.get("notes"), retrieval.get("excerpt"))
            )[:6000]
        )
        overlap = len(terms & words)
        specific = row.get("tier") in {"discipline", "branch"}
        if overlap:
            candidates.append((not specific, -overlap, index))
        row["method_candidate"] = "not_selected"
    for _, _, index in sorted(candidates)[:3]:
        sources[index]["method_candidate"] = "selected"


_FAILURE_CAUSES = {
    "no_extractable_text",
    "access_or_script_interstitial",
    "navigation_or_index_only",
    "headings_only",
    "non_content_html_shell",
    "known_incomplete_extract",
    "extraction_failed",
}


# Only stable, bounded transport reason codes enter failure history. Arbitrary
# exception messages may contain URLs or other sensitive details.
_ACQUISITION_FAILURE_CAUSES = {
    "binary_response_is_not_pdf",
    "dns_failed",
    "document_too_large",
    "evidence_fetch_deadline",
    "external_authority_revoked",
    "https_redirect_downgrade",
    "imported_source_integrity_failed",
    "incomplete_http_document",
    "invalid_host",
    "invalid_port",
    "invalid_url",
    "non_https_or_credential_url",
    "nonstandard_port",
    "private_or_unroutable_address",
    "redirect_unresolved",
    "robots_disallowed",
    "robots_http_401",
    "robots_http_403",
    "robots_policy_deadline",
    "robots_policy_unavailable",
    "robots_redirect_invalid",
    "robots_redirect_limit",
    "robots_redirect_loop",
    "robots_redirect_nonpolicy",
    "robots_redirect_retry_after",
    "robots_redirect_unsafe",
    "source_snapshot_integrity_failed",
    "too_many_redirects",
    "unapproved_external_destination",
    "unsupported_compression",
    "unsupported_media_type",
}


def _acquisition_failure_cause(reason: Any) -> str | None:
    if not isinstance(reason, str):
        return None
    if reason in _ACQUISITION_FAILURE_CAUSES or re.fullmatch(
        r"(?:robots_redirect_)?http_[1-5][0-9]{2}", reason
    ):
        return reason
    if reason in {"timed out", "timed_out"}:
        return "evidence_fetch_deadline"
    return None


def record_source_failure(
    stage: dict[str, Any], source: Mapping[str, Any], *, recorded_at: str
) -> None:
    """Retain bounded typed acquisition failure history across explicit Resume."""
    history = stage.setdefault("failure_history", [])
    if not isinstance(history, list):
        raise TypeError("invalid_source_failure_history")
    omitted = stage.get("failure_history_omitted_count", 0)
    if type(omitted) is not int or omitted < 0:
        raise ValueError("invalid_source_failure_history")
    quality = source.get("extraction_quality")
    quality = quality if isinstance(quality, Mapping) else {}
    reason = quality.get("reason")
    retrieval = source.get("retrieval_status")
    state = quality.get("state")
    acquisition_cause = _acquisition_failure_cause(source.get("reason"))
    cause = (
        acquisition_cause
        if acquisition_cause is not None and retrieval != "retrieved"
        else reason
        if isinstance(reason, str) and reason in _FAILURE_CAUSES
        else "incomplete_extract"
        if source.get("incomplete_extract") is True
        else "retrieval_unavailable"
        if retrieval == "unavailable" or source.get("status") == "unavailable"
        else "unclassified_source_failure"
    )
    history.append(
        {
            "source_id": source.get("id"),
            "content_sha256": source.get("content_sha256") or source.get("sha256"),
            "excerpt_sha256": source.get("excerpt_sha256"),
            "retrieval_status": retrieval
            if retrieval in ("retrieved", "unavailable")
            else "unknown",
            "extraction_state": state
            if state in ("adequate", "partial", "inadequate")
            else "unknown",
            "cause": cause,
            "recorded_at": recorded_at,
            "attempt_number": omitted + len(history) + 1,
        }
    )
    if len(history) > 64:
        discarded = len(history) - 64
        del history[:discarded]
        stage["failure_history_omitted_count"] = omitted + discarded
