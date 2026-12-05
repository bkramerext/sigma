"""Reader-facing citations to the exact saved source extracts used by claims."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import date
from typing import Any
from urllib.parse import unquote, urlsplit

from sigma import scholarly_references

INSTRUCTIONS = (
    "When a claim uses a supplied or retrieved external document, include that document's "
    "exact source ID in evidence_refs, in addition to any internal research artifacts. "
    "Do not cite a current unread pointer, invent document metadata, or present a source "
    "assertion as independent verification. Cite at document level when a passage is not "
    "known; retain exact quoted passages and PDF page labels where available. For a "
    "material documentary claim, include its relevant exact quotation in claim reasoning "
    "where available; preserve the source's qualifications and distinguish contrary evidence."
)


def _digest(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _saved_extract(row: Mapping[str, Any]) -> bool:
    text = row.get("excerpt")
    return (
        row.get("status") == "retrieved"
        and not row.get("retracted")
        and not row.get("retracted_by_artifact_ids")
        and isinstance(text, str)
        and bool(text.strip())
        and _digest(row.get("content_sha256") or row.get("sha256"))
        and row.get("excerpt_sha256") == hashlib.sha256(text.encode()).hexdigest()
    )


def _http_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    try:
        url = urlsplit(value)
        if (
            url.scheme in {"https", "http"}
            and url.hostname
            and url.username is None
            and url.password is None
            and not any(character.isspace() for character in value)
        ):
            return value
    except ValueError:
        pass
    return ""


def _public_url(value: Any) -> str:
    url = _http_url(value)
    if not url or "?" in url or "#" in url:
        return ""
    return url


def saved_optional_ref(row: Mapping[str, Any]) -> str | None:
    """Identify a retrieved optional document from its exact saved extract."""
    if not _saved_extract(row) or not _digest(row.get("content_sha256")):
        return None
    url = _http_url(row.get("url"))
    identifier = "external:" + hashlib.sha256(url.encode()).hexdigest()
    if not url or row.get("id") != identifier:
        return None
    return f"{identifier}:v:{row['content_sha256']}:{row['excerpt_sha256']}"


def freeze_optional_sources(sources: list[dict[str, Any]], sessions: list[dict[str, Any]]) -> None:
    """Project saved non-scholarly optional extracts with their exact version IDs.

    The saved session is the provenance here; this does not re-fetch or claim
    that the bytes have been independently verified. Keep the full session ledger.
    """
    seen = {source["id"] for source in sources}
    for session in sessions:
        origin = session.get("id")
        rows = session.get("optional_external_evidence")
        if not isinstance(origin, str) or not isinstance(rows, list):
            continue
        for row in rows:
            ref = saved_optional_ref(row) if isinstance(row, dict) else None
            if ref is not None and ref not in seen:
                sources.append(
                    {
                        "id": ref,
                        "kind": "external_source",
                        "data": row,
                        "origin_session_id": origin,
                    }
                )
                seen.add(ref)


def _quoted_pages(claim: Mapping[str, Any], excerpt: str) -> list[int]:
    """Locate only literal quoted passages, not inferred support or guessed pages."""
    chunks = re.split(r"(?m)^\[PDF page ([1-9]\d*)\]\n", excerpt)
    if len(chunks) < 3:
        return []
    text = str(claim.get("statement", "")) + "\n" + str(claim.get("reasoning", ""))
    quotes = [
        match.group(1) or match.group(2)
        for match in re.finditer(r'"([^"\n]{20,})"|“([^”\n]{20,})”', text)
    ]
    pages: set[int] = set()
    for quote in quotes:
        matched = [
            int(chunks[index]) for index in range(1, len(chunks), 2) if quote in chunks[index + 1]
        ]
        if len(matched) == 1:
            pages.add(matched[0])
    return sorted(pages)


_COMMON_WORDS = frozenset(
    {
        "about",
        "across",
        "after",
        "also",
        "among",
        "and",
        "are",
        "been",
        "before",
        "being",
        "both",
        "can",
        "could",
        "does",
        "each",
        "from",
        "had",
        "has",
        "have",
        "here",
        "into",
        "its",
        "may",
        "more",
        "most",
        "must",
        "not",
        "only",
        "other",
        "our",
        "over",
        "record",
        "recorded",
        "research",
        "result",
        "results",
        "said",
        "saved",
        "should",
        "since",
        "source",
        "sources",
        "such",
        "than",
        "that",
        "the",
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
        "upon",
        "use",
        "used",
        "using",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "will",
        "with",
        "within",
        "would",
    }
)


def _terms(text: str) -> set[str]:
    return {
        word
        for word in re.findall(r"[^\W_]+", text.casefold())
        if len(word) >= 3 and word not in _COMMON_WORDS
    }


def _related(left: str, right: str) -> bool:
    terms = _terms(left)
    return len(terms & _terms(right)) >= max(3, (len(terms) + 1) // 2)


def discussed(claim: Mapping[str, Any], narrative: str) -> bool:
    """A conservative discussion locator, not a semantic-support judgment."""
    statement = str(claim.get("statement", ""))
    normalized = " ".join(statement.casefold().split())
    return bool(
        normalized
        and (normalized in " ".join(narrative.casefold().split()) or _related(statement, narrative))
    )


def _passage(claim: Mapping[str, Any], excerpt: str) -> dict[str, Any]:
    """Locate exact saved text; a lexical match never establishes entailment."""
    statement = str(claim.get("statement", ""))
    reasoning = str(claim.get("reasoning", ""))
    quotations = [
        match.group(1) or match.group(2)
        for match in re.finditer(r'"([^"\n]+)"|“([^”\n]+)”', statement + "\n" + reasoning)
    ]
    # A complete short proposition is eligible if it occurs unambiguously
    # at word boundaries. Generic quotations in reasoning from a different
    # source cannot independently authorize a citation for this claim.
    for quotation in [statement, *quotations]:
        quotation = quotation.strip()
        if len(quotation) < 10:
            continue
        if quotation != statement.strip() and not _related(statement, quotation):
            continue
        matches = list(re.finditer(r"(?<!\w)" + re.escape(quotation) + r"(?!\w)", excerpt))
        if len(matches) == 1:
            start, end = matches[0].span()
            return {
                "passage_status": "exact_text",
                "passage_start": start,
                "passage_end": end,
                "passage_text": excerpt[start:end],
            }
    # Keep a bounded contiguous slice of the original saved text. Compare
    # sentences (not the entire document or unrelated author reasoning).
    best: tuple[int, int, int] | None = None
    terms = _terms(statement)
    for match in re.finditer(r"[^\n.!?]+(?:[.!?]+|(?=\n|$))", excerpt):
        start, end = match.span()
        if end - start > 1500:
            continue
        text = match.group()
        overlap = len(terms & _terms(text))
        if _related(statement, text) and (best is None or overlap > best[0]):
            best = (overlap, start, end)
    if best is not None:
        _, start, end = best
        return {
            "passage_status": "related_text",
            "passage_start": start,
            "passage_end": end,
            "passage_text": excerpt[start:end],
        }
    return {"passage_status": "unlocated"}


def _passage_pages(passage: Mapping[str, Any], excerpt: str) -> list[int]:
    """Locate the selected saved passage, never another reasoning quotation."""
    start = passage.get("passage_start")
    end = passage.get("passage_end")
    if not isinstance(start, int) or not isinstance(end, int) or not 0 <= start < end:
        return []
    markers = list(re.finditer(r"(?m)^\[PDF page ([1-9]\d*)\]\n", excerpt))
    pages = [int(marker.group(1)) for marker in markers]
    if len(pages) != len(set(pages)):
        return []
    for index, marker in enumerate(markers):
        limit = markers[index + 1].start() if index + 1 < len(markers) else len(excerpt)
        if marker.end() <= start < end <= limit:
            return [pages[index]]
    return []


def prune_unused_reader_bibliography(tex: str, reader_keys: set[str]) -> str:
    """Remove only reader entries orphaned when generated figures are stripped."""
    bibliography = re.search(
        r"\\begin\{thebibliography\}\{[^{}]*\}(.*?)\\end\{thebibliography\}",
        tex,
        re.DOTALL,
    )
    if bibliography is None:
        return tex
    cited = {
        key.strip()
        for match in re.finditer(
            r"\\(?:no)?cite[A-Za-z]*\*?\s*(?:\[[^\]\n]*\]\s*){0,2}\{([^{}]+)\}",
            tex,
        )
        for key in match.group(1).split(",")
    }
    body = bibliography.group(1)
    items = list(re.finditer(r"(?m)^[ \t]*\\bibitem\{([^{}]+)\}", body))
    if not items:
        return tex
    retained = [body[: items[0].start()]]
    for index, item in enumerate(items):
        end = items[index + 1].start() if index + 1 < len(items) else len(body)
        key = item.group(1)
        if key not in reader_keys or key in cited:
            retained.append(body[item.start() : end])
    remaining = "".join(retained)
    if not remaining.strip():
        return tex[: bibliography.start()] + tex[bibliography.end() :]
    return tex[: bibliography.start(1)] + remaining + tex[bibliography.end(1) :]


def _reader_label(source: Mapping[str, Any], row: Mapping[str, Any], url: str, label: str) -> str:
    """Use inspected metadata or visibly identified saved locator/filename."""
    if label == "Saved external document":
        locator = url or _http_url(row.get("resolved_url") or row.get("url"))
        if locator:
            parsed = urlsplit(locator)
            label = "Saved document at " + str(parsed.hostname)
            # Never expose query-bearing locators or decoded control characters.
            path = unquote(parsed.path).strip("/") if url else ""
            path = "".join(character for character in path if character.isprintable())
            location = " / ".join(part for part in path.split("/") if part)
            if location:
                location = " ".join(location.replace("-", " ").replace("_", " ").split())
                label += " — " + location[:160]
    elif source.get("kind") == "uploaded_pdf":
        label = "Supplied PDF: " + " ".join(label.replace("_", " ").split())[:180]
    excerpt = str(row.get("excerpt", ""))
    if "SIGMA AI-assisted research synthesis" in excerpt[:4000]:
        label = "Prior SIGMA research synthesis (secondary context): " + label
    scope = source.get("source_material_scope", {})
    if isinstance(scope, Mapping) and scope.get("disposition") == "historical_only":
        label += " (historical saved version)"
    retrieved = row.get("retrieved_at")
    if isinstance(retrieved, str):
        try:
            day = date.fromisoformat(retrieved[:10])
        except ValueError:
            pass
        else:
            label += " (retrieved " + day.isoformat() + ")"
    return label


def _conventional_label(
    source: Mapping[str, Any],
    row: Mapping[str, Any],
    url: str,
    metadata: Mapping[str, Any] | None,
) -> str:
    """Identify an actual document without treating retrieval state as its name."""
    if metadata is not None:
        label = ", ".join(metadata["authors"]) + ". " + metadata["title"] + ". " + metadata["year"]
    elif source.get("kind") == "uploaded_pdf":
        filename = row.get("filename")
        label = (
            re.split(r"[/\\]", filename)[-1]
            if isinstance(filename, str) and filename.strip()
            else "Unidentified supplied PDF"
        )
        label = "".join(character for character in label if character.isprintable())
        label = " ".join(label.split()) or "Unidentified supplied PDF"
    else:
        label = url or "Unidentified external document"
    if "SIGMA AI-assisted research synthesis" in str(row.get("excerpt", ""))[:4000]:
        label += " (prior AI-assisted synthesis; secondary context)"
    scope = source.get("source_material_scope", {})
    if isinstance(scope, Mapping) and scope.get("disposition") == "historical_only":
        label += " (historical version)"
    return label


def _document_records(
    package: Mapping[str, Any],
    scholarly_audit: list[dict[str, Any]],
    *,
    passage_aware: bool,
    conventional: bool,
) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    metadata = scholarly_references.catalog(package)
    linked = {
        row["source_ref"]: row["citation_key"]
        for row in scholarly_audit
        if row.get("status") == "source_linked" and row.get("citation_key")
    }
    documents: dict[str, dict[str, Any]] = {}
    for source in package.get("sources", []):
        row = source.get("data")
        ref = source.get("id")
        if (
            source.get("kind")
            not in {"uploaded_pdf", "uploaded_link", "external_source", "external_scholarly_source"}
            or not isinstance(ref, str)
            or not isinstance(row, dict)
            or (
                isinstance(source.get("source_material_scope"), Mapping)
                and source["source_material_scope"].get("disposition") == "current_unread"
            )
            or not _saved_extract(row)
        ):
            continue
        if source["kind"] == "external_source" and saved_optional_ref(row) != ref:
            continue
        if passage_aware:
            scope = source.get("source_material_scope")
            if source["kind"] in {"external_source", "external_scholarly_source"}:
                if scope is not None or saved_optional_ref(row) != ref:
                    continue
            elif not isinstance(scope, Mapping) or scope.get("disposition") not in {
                "historical_only",
                "prior_read_matches_selection",
            }:
                continue
        digest = row.get("content_sha256") or row["sha256"]
        raw_url = row.get("resolved_url") or row.get("url")
        url = _public_url(raw_url)
        filename = row.get("filename")
        if ref in metadata:
            info = metadata[ref]
            label = ", ".join(info["authors"]) + ". " + info["title"] + ". " + info["year"]
            url = info["locator"]
        elif source["kind"] == "uploaded_pdf":
            label = filename if isinstance(filename, str) and filename.strip() else "Supplied PDF"
        else:
            label = "Saved external document"
        if passage_aware:
            label = _reader_label(source, row, url, label)
        identity = json.dumps(
            [label, url or raw_url, digest, row["excerpt_sha256"]],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        key = (
            linked.get(ref) or "sigma-source-" + hashlib.sha256(identity.encode()).hexdigest()[:24]
        )
        if conventional:
            label = _conventional_label(source, row, url, metadata.get(ref))
        documents[ref] = {
            "key": key,
            "label": label,
            "locator": url,
            "content_sha256": digest,
            "excerpt_sha256": row["excerpt_sha256"],
            "incomplete_extract": bool(row.get("incomplete_extract")),
            "excerpt": row["excerpt"],
            "pdf": source["kind"] == "uploaded_pdf" or row.get("content_type") == "application/pdf",
        }

    return documents, linked


def reader_reference_labels(package: Mapping[str, Any]) -> dict[str, str]:
    """Only exact saved document references; never guess an alias or unread source."""
    documents, _ = _document_records(package, [], passage_aware=True, conventional=True)
    labels: dict[str, str] = {}
    for ref, document in documents.items():
        label = document["label"]
        if not label.startswith("Unidentified "):
            labels[ref] = label + (" (partial extract)" if document["incomplete_extract"] else "")
    return labels


def project_exact_refs(text: str, labels: Mapping[str, str]) -> str:
    """Replace complete document tokens once, including an existing bracket pair."""
    if not labels:
        return text
    alternatives = "|".join(re.escape(ref) for ref in sorted(labels, key=len, reverse=True))
    pattern = re.compile(
        r"(?<![\w:-])(?:\[(" + alternatives + r")\]|(" + alternatives + r"))(?![\w:-])"
    )
    return pattern.sub(lambda match: "[" + labels[match.group(1) or match.group(2)] + "]", text)


def resolve(
    draft: Mapping[str, Any],
    package: Mapping[str, Any],
    scholarly_audit: list[dict[str, Any]],
    *,
    passage_aware: bool = False,
    conventional: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve direct claim/source associations without changing scientific status."""
    documents, linked = _document_records(
        package, scholarly_audit, passage_aware=passage_aware, conventional=conventional
    )

    citations: list[dict[str, Any]] = []
    bibliography: dict[str, dict[str, Any]] = {}
    for claim in draft.get("claims", []):
        for ref in dict.fromkeys(claim.get("evidence_refs", [])):
            document = documents.get(ref)
            if document is None:
                continue
            passage = _passage(claim, document["excerpt"]) if passage_aware else {}
            citations.append(
                {
                    "claim_id": claim["id"],
                    "source_ref": ref,
                    "citation_key": document["key"],
                    **passage,
                    "quoted_pdf_pages": (
                        (
                            _passage_pages(passage, document["excerpt"])
                            if passage_aware
                            else _quoted_pages(claim, document["excerpt"])
                        )
                        if document["pdf"]
                        else []
                    ),
                }
            )
            if ref not in linked and passage.get("passage_status") != "unlocated":
                bibliography.setdefault(
                    document["key"],
                    {
                        key: value
                        for key, value in document.items()
                        if key not in {"excerpt", "pdf"}
                    },
                )
    return citations, list(bibliography.values())
