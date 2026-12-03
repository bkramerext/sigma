"""Reader-facing citations to the exact saved source extracts used by claims."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

from sigma import scholarly_references

INSTRUCTIONS = (
    "When a claim uses a supplied or retrieved external document, include that document's "
    "exact source ID in evidence_refs, in addition to any internal research artifacts. "
    "Do not cite a current unread pointer, invent document metadata, or present a source "
    "assertion as independent verification. Cite at document level when a passage is not "
    "known; retain exact quoted passages and PDF page labels where available."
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


def resolve(
    draft: Mapping[str, Any],
    package: Mapping[str, Any],
    scholarly_audit: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve direct claim/source associations without changing scientific status."""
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
            or source.get("source_material_scope", {}).get("disposition") == "current_unread"
            or not _saved_extract(row)
        ):
            continue
        if source["kind"] == "external_source" and saved_optional_ref(row) != ref:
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
        identity = json.dumps(
            [label, url or raw_url, digest, row["excerpt_sha256"]],
            ensure_ascii=False,
            separators=(",", ":"),
        )
        key = (
            linked.get(ref) or "sigma-source-" + hashlib.sha256(identity.encode()).hexdigest()[:24]
        )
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

    citations: list[dict[str, Any]] = []
    bibliography: dict[str, dict[str, Any]] = {}
    for claim in draft.get("claims", []):
        for ref in dict.fromkeys(claim.get("evidence_refs", [])):
            document = documents.get(ref)
            if document is None:
                continue
            citations.append(
                {
                    "claim_id": claim["id"],
                    "source_ref": ref,
                    "citation_key": document["key"],
                    "quoted_pdf_pages": (
                        _quoted_pages(claim, document["excerpt"]) if document["pdf"] else []
                    ),
                }
            )
            if ref not in linked:
                bibliography.setdefault(
                    document["key"],
                    {
                        key: value
                        for key, value in document.items()
                        if key not in {"excerpt", "pdf"}
                    },
                )
    return citations, list(bibliography.values())
