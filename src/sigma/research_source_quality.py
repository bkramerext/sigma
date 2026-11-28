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
        rows.append(
            {
                "id": source.get("id"),
                "retrieval_status": source.get("retrieval_status", "unknown"),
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
    return {
        "sources": rows,
        "material_gaps": [row["id"] for row in rows if row["quality"] != "adequate"],
        "status": "advisory_gaps"
        if any(row["quality"] != "adequate" for row in rows)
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
        or source.get("retracted")
        or source.get("retracted_by_artifact_ids")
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
                "passage_sha256": _digest(text[start:stop]),
                "context_start": context_start,
                "context_end": context_stop,
                "context": text[context_start:context_stop],
                "context_sha256": _digest(text[context_start:context_stop]),
                "publication_date": source.get("publication_date"),
                "retrieved_at": source.get("retrieved_at"),
                "source_incomplete": source.get("incomplete_extract"),
                "full_extract_available": True,
            }
        )
    return results


def lookup_saved_passages(
    record: Mapping[str, Any], *, query: str, limit: int = 4, byte_limit: int = 12000
) -> dict[str, Any]:
    """Lookup only this record's frozen sources, never perform network I/O."""
    stage = record.get("supplied_evidence_compilation")
    sources = stage.get("sources") if isinstance(stage, Mapping) else None
    if not isinstance(sources, list):
        sources = record.get("uploaded_project_evidence", [])
    optional = record.get("optional_external_evidence", [])
    if not isinstance(sources, list):
        sources = []
    if not isinstance(optional, list):
        optional = []
    rows = [row for row in [*sources, *optional] if isinstance(row, Mapping)]
    if not rows:
        return {"status": "missing", "passages": [], "omitted_count": 0}
    candidates: dict[str, dict[str, Any]] = {}
    conflicts: set[str] = set()
    for row in rows:
        for passage in query_passages(row, query):
            identifier = passage["id"]
            if identifier in candidates and candidates[identifier] != passage:
                conflicts.add(identifier)
            candidates[identifier] = passage
    for identifier in conflicts:
        candidates.pop(identifier, None)
    if not candidates:
        status = (
            "inaccessible"
            if conflicts
            or any(row.get("status") != "retrieved" or not row.get("excerpt") for row in rows)
            else "missing"
        )
        return {"status": status, "passages": [], "omitted_count": 0}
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
        "omitted_count": len(ranked) - len(selected),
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


def passage_permissions(context: Mapping[str, Any]) -> set[str]:
    """Only supplied, structurally exact, nonconflicting passage rows are citable.

    Permission applies to the visible passage, never an entire original source,
    proof, or obligation closure. A pointer or lookup history is insufficient.
    """
    rows = context.get("retrieved_source_passages")
    if not isinstance(rows, list):
        return set()
    accepted: dict[str, Any] = {}
    denied: set[str] = set()
    for row in rows:
        if not isinstance(row, Mapping) or not isinstance(row.get("id"), str):
            continue
        identifier = row["id"]
        if not valid_passage(row) or (identifier in accepted and accepted[identifier] != row):
            denied.add(identifier)
        else:
            accepted[identifier] = row
    return set(accepted) - denied


def claim_basis(step: Mapping[str, Any], context: Mapping[str, Any]) -> dict[str, Any]:
    """Record inspected source basis separately from the step's epistemic status."""
    ids = step.get("basis_passage_ids", [])
    if (
        not isinstance(ids, list)
        or len(ids) > MAX_PASSAGES
        or any(not isinstance(item, str) for item in ids)
    ):
        raise ValueError("invalid_passage_citations")
    if len(ids) != len(set(ids)) or not set(ids) <= passage_permissions(context):
        raise ValueError("passage_citation_not_supplied")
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
        "inspected_passage_ids": ids,
        "independently_verified": False,
    }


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
    terms = {word for word in _terms(query[:16000]) if len(word) > 3}
    candidates = []
    for index, row in enumerate(sources):
        retrieval = row.get("retrieval")
        if not isinstance(retrieval, Mapping) or retrieval.get("status") != "retrieved":
            row["method_candidate"] = "unavailable"
            continue
        quality = retrieval.get("extraction_quality")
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
        if overlap or specific:
            candidates.append((-overlap, not specific, index))
        row["method_candidate"] = "not_selected"
    for _, _, index in sorted(candidates)[:3]:
        sources[index]["method_candidate"] = "selected"
