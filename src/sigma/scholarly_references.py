"""Scholarly metadata from inspected document bytes, never from model recall."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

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
    matches = [_YEAR.match(date) for date in dates]
    if any(match is None for match in matches):
        return None
    years = {match.group() for match in matches if match is not None}
    venues = {one(key) for key in ("journal_title", "conference_title", "book_title") if one(key)}
    authors = values.get("citation_author", [])
    doi = one("doi")
    arxiv_id = one("arxiv_id")
    if arxiv_id and (
        parsed.hostname not in {"arxiv.org", "www.arxiv.org"}
        or not _ARXIV.fullmatch(arxiv_id)
    ):
        return None
    if not venues and arxiv_id:
        venues.add("arXiv preprint")
    if (
        not one("title")
        or not authors
        or len(authors) > _MAX_AUTHORS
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
            "https://doi.org/" + doi
            if doi
            else "https://arxiv.org/abs/" + arxiv_id
            if arxiv_id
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


def _exact_saved_metadata(path: str, session_id: str, row: dict[str, Any]) -> dict[str, Any] | None:
    """Read only canonical project-scoped source snapshots, never arbitrary paths."""
    from sigma import project_evidence
    from sigma import research_supplied_evidence as supplied
    from sigma.projects import ProjectError, project_write_lock

    try:
        if str(UUID(session_id)) != session_id:
            return None
        identifier = row.get("id")
        if row.get("status") != "retrieved" or not isinstance(identifier, str):
            return None
        if row.get("content_type") != "text/html" or row.get("incomplete_extract"):
            return None
        with project_write_lock(path, advance_revision=False):
            if identifier.startswith("uploaded-link:"):
                descriptor = supplied._descriptor_from_entry(row)
                version_key = row.get("source_version_key")
                if isinstance(version_key, str):
                    snapshot = supplied._version_snapshot(session_id, descriptor, version_key)
                    if supplied._version_receipt(path, snapshot, descriptor, version_key) != row:
                        return None
                    raw = project_evidence._read(path, snapshot + ".bin")
                else:
                    source_id = identifier.split(":", 1)[1]
                    if re.fullmatch(r"[0-9a-f]{32}", source_id) is None:
                        return None
                    snapshot = f"artifacts/source_material/snapshots/{session_id}/{source_id}"
                    if row.get("snapshot_path") not in {None, snapshot}:
                        return None
                    frozen = supplied._read_frozen_link(path, snapshot, descriptor["url"])
                    if frozen is None:
                        return None
                    raw, media, resolved = frozen[0]
                    if media != row["content_type"] or resolved != row.get("resolved_url"):
                        return None
            elif identifier.startswith("external:"):
                url = row.get("url")
                number = row.get("acquisition_attempt_number")
                if (
                    not isinstance(url, str)
                    or identifier != "external:" + hashlib.sha256(url.encode()).hexdigest()
                    or type(number) is not int
                    or not 1 <= number <= supplied.MAX_OPTIONAL_ATTEMPTS
                ):
                    return None
                prefix = f"artifacts/source_material/snapshots/{session_id}/optional"
                member = f"{prefix}/{number}.bin"
                if row.get("snapshot_path") != member:
                    return None
                receipt = project_evidence._read(path, prefix + "/acquisition.json")
                if receipt is None or len(receipt) > 20_000_000:
                    return None
                ledger = json.loads(receipt)
                attempts = ledger.get("attempts")
                if (
                    ledger.get("version") != 1
                    or not isinstance(attempts, list)
                    or not number <= len(attempts) <= supplied.MAX_OPTIONAL_ATTEMPTS
                ):
                    return None
                attempt = attempts[number - 1]
                if (
                    attempt.get("number") != number
                    or attempt.get("status") != "finished"
                    or attempt.get("url") != url
                    or attempt.get("source") != row
                ):
                    return None
                raw = project_evidence._read(path, member)
            else:
                return None
            if raw is None or len(raw) > supplied.MAX_REMOTE_BYTES:
                return None
            metadata = verified_metadata(row, raw)
            if metadata is None:
                return None
            # Receipt digests bind both representations but are not enough to
            # show that the quoted excerpt actually occurs in the raw source.
            # Re-run the bounded offline extraction on the exact same bytes.
            reread = supplied.read_link(row["url"], (raw, row["content_type"], row["resolved_url"]))
            if (
                reread.get("status") != "retrieved"
                or reread.get("incomplete_extract")
                or reread.get("excerpt") != row.get("excerpt")
            ):
                return None
            return metadata
    except (ValueError, TypeError, KeyError, AttributeError, OSError, ProjectError):
        return None


def freeze_sources(
    path: str, sources: list[dict[str, Any]], sessions: list[dict[str, Any]]
) -> None:
    """Add exact receipt-backed scholarly identity without changing source IDs."""
    for source in sources:
        scope = source.get("source_material_scope")
        row = source.get("data")
        if (
            source.get("kind") != "uploaded_link"
            or not isinstance(row, dict)
            or not isinstance(scope, dict)
            or scope.get("disposition") == "current_unread"
        ):
            continue
        for origin in scope.get("origin_session_ids", []):
            if not isinstance(origin, str):
                continue
            metadata = _exact_saved_metadata(path, origin, row)
            if metadata is not None:
                source["scholarly_reference"] = metadata
                break

    seen = {source["id"] for source in sources}
    for session in sessions:
        origin = session.get("id")
        if not isinstance(origin, str):
            continue
        rows = session.get("optional_external_evidence")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            metadata = _exact_saved_metadata(path, origin, row)
            if metadata is None:
                continue
            source_ref = f"{row['id']}:v:{row['content_sha256']}:{row['excerpt_sha256']}"
            if source_ref in seen:
                continue
            seen.add(source_ref)
            sources.append(
                {
                    "id": source_ref,
                    "kind": "external_scholarly_source",
                    "data": row,
                    "scholarly_reference": metadata,
                    "origin_session_id": origin,
                }
            )


def catalog(package: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Project frozen scholarly records, not arbitrary artifact metadata."""
    result: dict[str, dict[str, Any]] = {}
    for source in package.get("sources", []):
        if not isinstance(source, dict) or source.get("kind") not in {
            "uploaded_link",
            "external_scholarly_source",
        }:
            continue
        ref = source.get("id")
        metadata = source.get("scholarly_reference")
        data = source.get("data")
        scope = source.get("source_material_scope", {})
        if (
            not isinstance(ref, str)
            or not isinstance(metadata, dict)
            or not isinstance(data, dict)
            or not isinstance(scope, dict)
            or scope.get("disposition") == "current_unread"
            or data.get("status") != "retrieved"
            or data.get("incomplete_extract")
            or data.get("retracted")
            or data.get("retracted_by_artifact_ids")
            or not isinstance(data.get("excerpt"), str)
            or data.get("excerpt_sha256") != hashlib.sha256(data["excerpt"].encode()).hexdigest()
            or not isinstance(data.get("content_sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", data["content_sha256"])
        ):
            continue
        authors = metadata.get("authors")
        text_fields = (
            "title",
            "year",
            "venue",
            "volume",
            "issue",
            "first_page",
            "last_page",
            "locator",
            "metadata_origin",
        )
        if (
            set(metadata) != {"authors", *text_fields}
            or not isinstance(authors, list)
            or not 1 <= len(authors) <= _MAX_AUTHORS
            or any(not isinstance(a, str) or not 0 < len(a) <= _MAX_VALUE for a in authors)
            or sum(map(len, authors)) > 4000
            or any(
                not isinstance(metadata.get(key), str) or len(metadata[key]) > 2048
                for key in text_fields
            )
            or not metadata["title"]
            or not metadata["venue"]
            or not re.fullmatch(r"\d{4}", metadata["year"])
            or metadata["metadata_origin"] != "inspected_html_citation_tags"
        ):
            continue
        try:
            locator = urlsplit(metadata["locator"])
            if (
                locator.scheme not in {"http", "https"}
                or not locator.hostname
                or locator.username
                or locator.password
                or locator.query
                or locator.fragment
            ):
                continue
        except ValueError:
            continue
        result[ref] = metadata
    return result


# A named theorem dependency is different from an internal proof/claim ID.
# Exact quoted text is a traceable basis, not a semantic verification of applicability.
INSTRUCTIONS = (
    "Identify every externally invoked named theorem, published result or scholarly "
    "authority in scholarly_dependencies on its relevant claim. Give the theorem/result "
    "name, an exact scholarly source_ref also present in evidence_refs, and a contiguous "
    "verbatim supporting quotation from that source's saved excerpt. Only sources carrying "
    "scholarly_reference or entries in scholarly_source_catalog are eligible. If the source "
    "or quotation is missing, use null source_ref and an empty quotation. Never fabricate "
    "author/title/year/DOI, infer citation support from internal artifacts, or emit raw "
    "bibliographic citations. The renderer supplies linked citations. Elementary "
    "self-contained derivations need no external dependency. A linked quotation does "
    "not establish applicability or independently verify a theorem."
)

# Conservative legacy guard for externally attributed mathematical results. This is
# advisory only; arbitrary theorem names cannot be identified exhaustively by regex.
_NAMED_RESULT = re.compile(
    r"\b(?:[A-Z][A-Za-zÀ-ÖØ-öø-ÿ]+(?:[–—-][A-Z][A-Za-zÀ-ÖØ-öø-ÿ]+)+"
    r"(?:\s+(?:theorem|lemma|inequality)|(?=\s+(?:gives|implies|settles|states|yields|establishes)))"
    r"|[A-Z][A-Za-zÀ-ÖØ-öø-ÿ]+[’']s\s+"
    r"(?:[a-z]+\s+){0,3}(?:theorem|lemma|inequality))\b"
)


def named_results(text: str) -> list[str]:
    return list(dict.fromkeys(match.group() for match in _NAMED_RESULT.finditer(text)))


def normalized_name(text: str) -> str:
    return " ".join(text.casefold().replace("’", "'").replace("–", "-").replace("—", "-").split())


def prompt_catalog(
    package: Mapping[str, Any],
    *,
    allowed_refs: set[str] | None = None,
    max_bytes: int = 24_000,
) -> list[dict[str, Any]]:
    """Deliver bounded exact source excerpts and their metadata to an author."""
    references = catalog(package)
    result: list[dict[str, Any]] = []
    used = 2
    for source in package.get("sources", []):
        ref = source["id"]
        if ref not in references or (allowed_refs is not None and ref not in allowed_refs):
            continue
        excerpt = source["data"]["excerpt"]
        entry = {
            "source_ref": ref,
            "scholarly_reference": references[ref],
            "excerpt": excerpt[:6000],
            "excerpt_truncated": len(excerpt) > 6000,
        }
        size = len(json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode())
        if used + size + 1 <= max_bytes:
            result.append(entry)
            used += size + 1
    return result


def resolve(
    claims: list[dict[str, Any]], package: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Resolve only explicit claim/source/quotation links to exact saved excerpts.

    Return a dependency audit and deduplicated bibliography. Conflicting metadata
    for the same locator is not silently resolved. No model-supplied metadata
    participates in bibliography construction.
    """
    references = catalog(package)
    sources = {source["id"]: source["data"] for source in package.get("sources", [])}
    identities: dict[str, set[str]] = {}
    for metadata in references.values():
        locator = metadata["locator"]
        identity = json.dumps(metadata, ensure_ascii=False, sort_keys=True)
        identities.setdefault(locator, set()).add(identity)

    audit: list[dict[str, Any]] = []
    bibliography: dict[str, dict[str, Any]] = {}
    for claim in claims:
        declared = claim.get("scholarly_dependencies", [])
        for dependency in declared:
            name = dependency["name"]
            ref = dependency["source_ref"]
            quotation = dependency["quotation"]
            metadata = references.get(ref)
            record = {
                "claim_id": claim["id"],
                "name": name,
                "source_ref": ref,
                "quotation": quotation,
                "status": "unresolved",
                "reason": "missing_or_unverified_scholarly_source",
                "citation_key": None,
            }
            if metadata is not None:
                if ref not in claim["evidence_refs"]:
                    record["reason"] = "source_not_linked_to_claim"
                elif len(identities[metadata["locator"]]) != 1:
                    record["reason"] = "conflicting_bibliographic_metadata"
                elif len(quotation.strip()) < 20 or quotation not in sources[ref]["excerpt"]:
                    record["reason"] = "missing_or_nonmatching_exact_quotation"
                else:
                    identity = next(iter(identities[metadata["locator"]]))
                    key = "sigma-ref-" + hashlib.sha256(identity.encode()).hexdigest()[:24]
                    record.update(
                        status="source_linked",
                        reason="exact_saved_quotation_not_independent_verification",
                        citation_key=key,
                    )
                    bibliography[key] = {"key": key, **metadata}
            audit.append(record)
        declared_names = [normalized_name(dep["name"]) for dep in declared]
        for name in named_results(claim["statement"] + " " + claim["reasoning"]):
            normalized = normalized_name(name)
            if not any(normalized in other or other in normalized for other in declared_names):
                audit.append(
                    {
                        "claim_id": claim["id"],
                        "name": name,
                        "source_ref": None,
                        "quotation": "",
                        "status": "unresolved",
                        "reason": "named_result_without_declared_source_dependency",
                        "citation_key": None,
                    }
                )
    return audit, list(bibliography.values())


def resolve_draft(
    draft: Mapping[str, Any], package: Mapping[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Also expose named theorem citations introduced in narrative-only prose."""
    audit, bibliography = resolve(draft.get("claims", []), package)
    groups: list[tuple[str, list[str], list[str]]] = [
        ("Abstract", [draft.get("abstract", "")], draft.get("abstract_claim_ids", [])),
        ("Framing", draft.get("problem_framing", []), draft.get("problem_framing_claim_ids", [])),
        ("Methods", draft.get("methods", []), draft.get("methods_claim_ids", [])),
        ("Conclusion", draft.get("conclusions", []), draft.get("conclusion_claim_ids", [])),
    ]
    for number, section in enumerate(draft.get("sections", []), 1):
        groups.append(
            (
                f"Section {number}",
                [
                    *section.get("paragraphs", []),
                    *(example["text"] for example in section.get("examples", [])),
                ],
                section.get("claim_ids", []),
            )
        )
    known: set[tuple[str, str]] = set()
    for location, paragraphs, claim_ids in groups:
        for name in named_results(" ".join(paragraphs)):
            normalized = normalized_name(name)
            if (location, normalized) in known:
                continue
            known.add((location, normalized))
            if any(
                row["claim_id"] in claim_ids
                and (
                    normalized in normalized_name(row["name"])
                    or normalized_name(row["name"]) in normalized
                )
                for row in audit
            ):
                continue
            audit.append(
                {
                    "claim_id": None,
                    "location": location,
                    "name": name,
                    "source_ref": None,
                    "quotation": "",
                    "status": "unresolved",
                    "reason": "narrative_named_result_without_linked_claim_dependency",
                    "citation_key": None,
                }
            )
    return audit, bibliography
