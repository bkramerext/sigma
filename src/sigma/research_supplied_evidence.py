"""Durable, bounded content compilation for user-supplied research evidence.

Unlike methodology pointers, supplied URLs must be fetched and read. All
network destinations use the reference fetcher's DNS-pinned public HTTP/HTTPS
validation, including each redirect. No user-supplied text is an instruction.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit
from uuid import UUID

from sigma import (
    project_evidence,
    research_reference_content,
    research_robots,
    research_source_quality,
    scholarly_metadata,
)
from sigma.projects import inspect_project, project_path, project_read_lock, project_write_lock
from sigma.research_evidence_dependencies import (
    acquisition_condition,
    acquisition_decision,
    acquisition_history,
    dependency_key,
    legacy_acquisition_conditions,
    lookup_facts,
)


@dataclass(frozen=True, slots=True)
class EvidenceIOPort:
    """Injected session persistence and trusted authority; no orchestration import."""

    read: Callable[[str, str], dict[str, Any]]
    save: Callable[[str, dict[str, Any]], None]
    current_authority: Callable[[str, str, dict[str, Any]], tuple[frozenset[str], int] | None]
    resolve_requests: Callable[[dict[str, Any], str, int], list[dict[str, Any]]] | None

    def __post_init__(self) -> None:
        if not all(callable(item) for item in (self.read, self.save, self.current_authority)):
            raise ValueError("Invalid evidence IO port")
        if self.resolve_requests is not None and not callable(self.resolve_requests):
            raise ValueError("Invalid evidence request resolver")


MAX_REMOTE_BYTES = 12 * 1024 * 1024
MAX_LINK_SECONDS = 10
MAX_EXTRACT = project_evidence.MAX_EXTRACT_CHARS
_RETRY_DELAYS_SECONDS = (0.25, 0.75)
_USER_AGENT = "SIGMA-SuppliedEvidence/1.0"
_TRANSIENT_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504}
_BINARY_PDF_MEDIA_TYPES = {"application/octet-stream", "binary/octet-stream", "application/x-pdf"}
_SUPPORTED_MEDIA_TYPES = {"application/pdf", "text/plain", "text/html"} | _BINARY_PDF_MEDIA_TYPES


@dataclass(slots=True)
class _SelectedDocument:
    url: str
    authority_check: Callable[[], bool] | None = None
    policy: str | None = None


_SELECTED_DOCUMENT: ContextVar[_SelectedDocument | None] = ContextVar(
    "selected_source_document", default=None
)


def _fetch_url_once(
    url: str,
    *,
    approved_urls: frozenset[str] | None = None,
    max_bytes: int = MAX_REMOTE_BYTES,
    authority_check: Callable[[], bool] | None = None,
) -> tuple[bytes, str, str]:
    selected = _SELECTED_DOCUMENT.get()
    if (
        selected is None
        or selected.url != url
        or approved_urls is not None
        or authority_check is not None
    ):
        selected = None
    else:
        authority_check = selected.authority_check
    current = url
    deadline = time.monotonic() + MAX_LINK_SECONDS
    for redirect_count in range(3):
        if authority_check is not None and not authority_check():
            raise ValueError("external_authority_revoked")
        if approved_urls is not None and not _approved_external_url(current, approved_urls):
            raise ValueError("unapproved_external_destination")
        endpoint = research_reference_content._public_endpoint(current, allow_http=True)
        host, host_header, _, path, address_info = endpoint
        family, socktype, proto, _, address = address_info
        use_tls = urlsplit(current).scheme == "https"
        if selected is not None and redirect_count == 0:
            selected.policy = research_robots.check_user_directed(
                endpoint,
                use_tls=use_tls,
                deadline=deadline,
                user_agent=_USER_AGENT,
                authority_check=authority_check,
                resolve_redirect=lambda target: research_reference_content._public_endpoint(
                    target, allow_http=True
                ),
            )
        else:
            research_robots.require_allowed(
                endpoint,
                use_tls=use_tls,
                deadline=deadline,
                user_agent=_USER_AGENT,
                authority_check=authority_check,
                resolve_redirect=lambda target: research_reference_content._public_endpoint(
                    target, allow_http=True
                ),
            )
        request = (
            f"GET {path} HTTP/1.1\r\nHost: {host_header}\r\n"
            "Accept: application/pdf, application/octet-stream, text/html, text/plain\r\n"
            f"Accept-Encoding: identity\r\nUser-Agent: {_USER_AGENT}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        if authority_check is not None and not authority_check():
            raise ValueError("external_authority_revoked")
        with socket.socket(family, socktype, proto) as raw:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("evidence_fetch_deadline")
            raw.settimeout(remaining)
            raw.connect(address)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("evidence_fetch_deadline")
            raw.settimeout(remaining)
            connection = (
                ssl.create_default_context().wrap_socket(raw, server_hostname=host)
                if use_tls
                else raw
            )
            with connection as secure:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("evidence_fetch_deadline")
                secure.settimeout(remaining)
                if authority_check is not None and not authority_check():
                    raise ValueError("external_authority_revoked")
                secure.sendall(request)
                response = http.client.HTTPResponse(secure)
                response.begin()
                status = response.status
                location = response.getheader("Location")
                if status in {301, 302, 303, 307, 308} and location:
                    if redirect_count == 2:
                        raise ValueError("too_many_redirects")
                    target = urljoin(current, location)
                    if urlsplit(current).scheme == "https" and urlsplit(target).scheme != "https":
                        raise ValueError("https_redirect_downgrade")
                    current = target
                    continue
                if status != 200:
                    raise ValueError(f"http_{status}")
                if response.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError("unsupported_compression")
                content_type = (
                    (response.getheader("Content-Type") or "").lower().split(";")[0].strip()
                )
                if content_type not in _SUPPORTED_MEDIA_TYPES:
                    raise ValueError("unsupported_media_type")
                declared = response.getheader("Content-Length")
                if declared and int(declared) > max_bytes:
                    raise ValueError("document_too_large")
                payload = bytearray()
                while len(payload) <= max_bytes:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("evidence_fetch_deadline")
                    secure.settimeout(remaining)
                    chunk = response.read1(min(16384, max_bytes + 1 - len(payload)))
                    if not chunk:
                        break
                    payload.extend(chunk)
                if len(payload) > max_bytes:
                    raise ValueError("document_too_large")
                if declared is not None and len(payload) != int(declared):
                    raise ValueError("incomplete_http_document")
                data = bytes(payload)
                # GitHub raw and other file hosts serve valid PDFs with a generic
                # binary media type. Accept only PDF-magic bytes, never arbitrary
                # binary content or an HTML error response posing as a PDF.
                if content_type in _BINARY_PDF_MEDIA_TYPES:
                    if not data.startswith(b"%PDF-"):
                        raise ValueError("binary_response_is_not_pdf")
                    content_type = "application/pdf"
                return data, content_type, current
    raise ValueError("redirect_unresolved")


def _transient_failure(exc: Exception) -> bool:
    if isinstance(exc, ssl.SSLError):
        return False
    if isinstance(exc, ValueError):
        return str(exc) == "incomplete_http_document" or str(exc) in {
            f"http_{status}" for status in _TRANSIENT_HTTP_STATUSES
        }
    return isinstance(exc, (OSError, http.client.HTTPException))


def _fetch_url(url: str) -> tuple[bytes, str, str]:
    """Bounded retry for transient failures, without retrying invalid sources.

    Every attempt repeats public-IP validation and redirect checks. Definitive
    failures (404, bad media type, invalid URL, TLS errors) fail immediately.
    """
    for attempt in range(len(_RETRY_DELAYS_SECONDS) + 1):
        try:
            return _fetch_url_once(url)
        except (ValueError, OSError, TimeoutError, http.client.HTTPException) as exc:
            if not _transient_failure(exc) or attempt == len(_RETRY_DELAYS_SECONDS):
                raise
            time.sleep(_RETRY_DELAYS_SECONDS[attempt])
    raise AssertionError("unreachable source fetch retry state")


def _fetch_selected_document(
    url: str, *, authority_check: Callable[[], bool] | None = None
) -> tuple[tuple[bytes, str, str], dict]:
    """Scope trusted authority to the original URL and this retrieval only."""
    selected = _SelectedDocument(url, authority_check)
    token = _SELECTED_DOCUMENT.set(selected)
    try:
        fetched = _fetch_url(url)
    finally:
        _SELECTED_DOCUMENT.reset(token)
    metadata = {"acquisition_intent": "user_directed"}
    if selected.policy is not None:
        metadata["robots_policy"] = selected.policy
    return fetched, metadata


def _fetch_supplied_entry(path: str, entry: dict) -> tuple[tuple[bytes, str, str], dict]:
    """Only the server-owned enabled Source Material roster grants direct intent."""
    url = entry["url"]
    identifier = entry.get("id")

    def still_selected() -> bool:
        try:
            return any(
                row.get("kind") == "link"
                and row.get("enabled", True)
                and "uploaded-link:" + str(row.get("id")) == identifier
                and row.get("url") == url
                for row in project_evidence.list_evidence(path)
            )
        except (OSError, ValueError, project_evidence.ProjectError):
            return False

    if still_selected():
        return _fetch_selected_document(url, authority_check=still_selected)
    return _fetch_url(url), {}


def read_link(url: str, fetched: tuple[bytes, str, str] | None = None) -> dict:
    """Read actual public HTTP/HTTPS content, or return a typed failure."""
    result = {
        "status": "unavailable",
        "url": url,
        "excerpt": "",
        "content_sha256": None,
        "excerpt_sha256": None,
        "reason": None,
        "retrieved_at": None,
        "incomplete_extract": True,
        "retrieval_status": "unavailable",
        "extraction_quality": research_source_quality.assess_extraction(None),
    }
    try:
        payload, content_type, resolved = fetched if fetched is not None else _fetch_url(url)
        result.update(
            retrieval_status="retrieved",
            resolved_url=resolved,
            content_type=content_type,
            content_sha256=hashlib.sha256(payload).hexdigest(),
            retrieved_at=datetime.now(UTC).isoformat(),
        )
        shape = None
        decoded = ""
        if content_type == "application/pdf":
            if not payload.startswith(b"%PDF-"):
                raise ValueError("invalid_pdf")
            pages, text, truncated = project_evidence._extract(payload)
            result["pages"] = pages
        else:
            decoded = payload.decode("utf-8")
            if content_type == "text/html":
                parser = research_reference_content._ReadableHTML()
                parser.feed(decoded)
                text = parser.text()
                shape = research_source_quality.html_shape(decoded)
            else:
                text = decoded
            if len(text) > MAX_EXTRACT:
                raise ValueError("document_exceeds_text_extraction_limit")
            truncated = False
        quality = research_source_quality.assess_extraction(text, incomplete=truncated, shape=shape)
        if (
            content_type == "text/html"
            and quality["reason"] in {"no_extractable_text", "non_content_html_shell"}
            and re.search(r"<noscript\b", decoded, re.IGNORECASE)
        ):
            # Exactly one local extraction fallback from the same saved bytes.
            fallback = research_reference_content._ReadableHTML(include_noscript=True)
            fallback.feed(decoded)
            alternate = fallback.text()
            alternate_quality = research_source_quality.assess_extraction(
                alternate,
                shape=research_source_quality.html_shape(decoded, include_noscript=True),
            )
            if alternate_quality["state"] == "adequate" and len(alternate) <= MAX_EXTRACT:
                text, quality = alternate, alternate_quality
                result["extraction_method"] = "noscript_static_fallback"
            else:
                result["alternative_extraction_status"] = "inadequate_or_over_limit"
        result["extraction_quality"] = quality
        if quality["state"] == "inadequate":
            result.setdefault("alternative_extraction_status", "no_supported_alternative")
            raise ValueError(quality["reason"])
        result.update(
            status="retrieved",
            resolved_url=resolved,
            content_type=content_type,
            excerpt=text,
            content_sha256=hashlib.sha256(payload).hexdigest(),
            excerpt_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            incomplete_extract=truncated,
            reason=None,
        )
        if content_type == "text/html":
            metadata = scholarly_metadata.extract_html(decoded, resolved)
            if metadata is not None:
                result["scholarly_metadata"] = metadata
    except (
        ValueError,
        OSError,
        TimeoutError,
        ssl.SSLError,
        http.client.HTTPException,
        project_evidence.ProjectError,
    ) as exc:
        result["reason"] = str(exc)[:160] or type(exc).__name__
        if (
            result["retrieval_status"] == "retrieved"
            and result["extraction_quality"]["state"] == "unknown"
        ):
            result["extraction_quality"] = {
                "state": "inadequate",
                "reason": "extraction_failed",
            }
            result["alternative_extraction_status"] = "no_supported_alternative"
    return result


def _import_member(url: str) -> str:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return f"artifacts/source_material/imports/{digest}.json"


def _imported_payload(path: str, url: str) -> tuple[tuple[bytes, str, str], dict] | None:
    raw = project_evidence._read(path, _import_member(url))
    if raw is None:
        return None
    try:
        record = json.loads(raw)
        payload = base64.b64decode(record["data"], validate=True)
        if (
            record["url"] == url
            and len(payload) <= MAX_REMOTE_BYTES
            and hashlib.sha256(payload).hexdigest() == record["sha256"]
            and record["content_type"] in _SUPPORTED_MEDIA_TYPES
        ):
            return (payload, record["content_type"], record["resolved_url"]), {
                "retrieved_at": record.get("retrieved_at"),
                "requested_url": record.get("requested_url", url),
                "acquisition_intent": record.get("acquisition_intent"),
                "robots_policy": record.get("robots_policy"),
            }
    except (ValueError, KeyError, TypeError):
        pass
    raise ValueError("imported_source_integrity_failed")


def import_link(
    path: str,
    url: str,
    *,
    identifier: str | None = None,
    expected_url: str | None = None,
    requested_url: str | None = None,
) -> dict:
    """Validate the same bytes research will read before publishing a link."""
    project_evidence._require_source_editor()
    project_evidence.list_evidence(path)
    canonical = project_evidence._validated_link_url(url)
    original = requested_url or canonical
    if len(original) > 2048 or any(ord(char) < 32 for char in original):
        raise project_evidence.ProjectError("Invalid original Source Material URL.")
    try:
        fetched, acquisition = _fetch_selected_document(canonical)
    except (ValueError, OSError, http.client.HTTPException) as exc:
        return {"status": "unavailable", "reason": str(exc)[:160]}
    result = read_link(canonical, fetched)
    if result["status"] != "retrieved" or result["incomplete_extract"]:
        return {"status": "unavailable", "reason": result["reason"] or "incomplete_extract"}
    payload, content_type, resolved = fetched
    member = _import_member(canonical)
    record = {
        "url": canonical,
        "requested_url": original,
        "resolved_url": resolved,
        "content_type": content_type,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "retrieved_at": result["retrieved_at"],
        "data": base64.b64encode(payload).decode("ascii"),
        **acquisition,
    }
    with project_write_lock(path):
        # Publish the validated snapshot first, so a committed link never
        # depends on an inaccessible second fetch. Roll back on a stale edit.
        previous = project_evidence._read(path, member)
        project_evidence._write(path, {member: json.dumps(record, sort_keys=True).encode()})
        try:
            if identifier is None:
                entry = project_evidence.add_link(path, canonical)
            else:
                entry = project_evidence.edit_link(
                    path, identifier, canonical, expected_url=expected_url
                )
        except Exception:
            project_evidence._write(path, {member: previous})
            raise
    return {"status": "imported", "entry": entry}


def discover_alternatives(path: str, url: str) -> dict:
    """Search for candidate copies only when an operator configured a search key.

    Search hits are suggestions, never authoritative evidence. Only normal
    import can admit a user-approved candidate into Source Material.
    """
    import httpx

    project_evidence._require_source_editor()
    project_evidence.list_evidence(path)
    canonical = project_evidence._validated_link_url(url)
    key = os.environ.get("SIGMA_SOURCE_SEARCH_BRAVE_API_KEY", "").strip()
    if not key:
        return {"status": "search_not_configured", "candidates": []}
    parsed = urlsplit(canonical)
    if parsed.query or parsed.fragment:
        return {"status": "manual_search_required", "candidates": []}
    # Search for document wording from the public path; never send query
    # parameters or fragments, which may carry access tokens.
    words = re.sub(r"[^\w ]+", " ", unquote(parsed.path)).strip()
    query = (words if len(words) >= 12 else f"{parsed.hostname} {words}")[:300]
    try:
        with httpx.Client(timeout=8, follow_redirects=False) as client:
            response = client.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": query, "count": 5},
                headers={"Accept": "application/json", "X-Subscription-Token": key},
            )
            response.raise_for_status()
            hits = response.json().get("web", {}).get("results", [])
    except (httpx.HTTPError, ValueError, AttributeError):
        return {"status": "search_unavailable", "candidates": []}
    candidates = []
    for hit in hits[:5]:
        if not isinstance(hit, dict):
            continue
        candidate = hit.get("url")
        if not isinstance(candidate, str) or candidate == canonical or len(candidate) > 2048:
            continue
        try:
            candidate = project_evidence._validated_link_url(candidate)
        except project_evidence.ProjectError:
            continue
        # No assumption of equivalence based on search metadata.
        candidates.append({"url": candidate, "title": str(hit.get("title") or candidate)[:200]})
    return {"status": "candidates" if candidates else "no_candidates", "candidates": candidates}


def _source_import_metadata(raw: Any, retrieved_at: Any) -> dict:
    """Restore only bounded provenance fields, never canonical evidence."""
    metadata = {}
    if retrieved_at is None or (isinstance(retrieved_at, str) and len(retrieved_at) <= 100):
        metadata["retrieved_at"] = retrieved_at
    requested_url = raw.get("requested_url") if isinstance(raw, dict) else None
    if (
        isinstance(requested_url, str)
        and 0 < len(requested_url) <= 2048
        and not any(ord(char) < 32 for char in requested_url)
    ):
        metadata["requested_url"] = requested_url
    if isinstance(raw, dict) and raw.get("acquisition_intent") == "user_directed":
        metadata["acquisition_intent"] = "user_directed"
        policy = raw.get("robots_policy")
        if isinstance(policy, str) and policy in {"allowed", "absent", "unavailable_server_error"}:
            metadata["robots_policy"] = policy
    return metadata


def _read_frozen_link(
    path: str, snapshot: str, url: str
) -> tuple[tuple[bytes, str, str], dict] | None:
    """Read a coherent pair under the caller's project lock; fail closed."""
    metadata = project_evidence._read(path, snapshot + ".json")
    binary = project_evidence._read(path, snapshot + ".bin")
    if metadata is None and binary is None:
        return None
    try:
        if metadata is None or binary is None:
            raise ValueError("incomplete_source_snapshot")
        saved = json.loads(metadata)
        if (
            saved["url"] != url
            or len(binary) > MAX_REMOTE_BYTES
            or saved["sha256"] != hashlib.sha256(binary).hexdigest()
            or saved["content_type"] not in _SUPPORTED_MEDIA_TYPES
            or not isinstance(saved["resolved_url"], str)
            or not saved["resolved_url"]
        ):
            raise ValueError("invalid_source_snapshot")
        return (binary, saved["content_type"], saved["resolved_url"]), _source_import_metadata(
            saved.get("import_metadata"), saved.get("retrieved_at")
        )
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("source_snapshot_integrity_failed") from exc


def _frozen_link_failure(entry: dict, exc: Exception) -> dict:
    return {
        **entry,
        "status": "unavailable",
        "retrieval_status": "unavailable",
        "extraction_quality": research_source_quality.assess_extraction(None),
        "reason": str(exc)[:160] or type(exc).__name__,
        "excerpt": "",
    }


def _descriptor_from_entry(entry: dict) -> dict:
    identifier = entry.get("id")
    if not isinstance(identifier, str) or not re.fullmatch(
        r"uploaded-(?:link|pdf):[0-9a-f]{32}", identifier
    ):
        raise ValueError("invalid_source_identity")
    if identifier.startswith("uploaded-pdf:"):
        digest = entry.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("invalid_source_identity")
        return {"id": identifier, "sha256": digest}
    url = entry.get("url")
    if (
        not isinstance(url, str)
        or not 0 < len(url) <= 2048
        or url != url.strip()
        or any(ord(char) < 32 for char in url)
    ):
        raise ValueError("invalid_source_identity")
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port not in {None, 443 if parsed.scheme == "https" else 80}
        ):
            raise ValueError("invalid_source_identity")
    except ValueError as exc:
        raise ValueError("invalid_source_identity") from exc
    digest = entry.get("import_sha256")
    if digest is not None and (
        not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
    ):
        raise ValueError("invalid_source_identity")
    return {"id": identifier, "url": url, "import_sha256": digest}


def source_descriptor(path: str, entry: dict) -> dict:
    """Capture a selected logical source and verified explicit import identity.

    No network request or extraction is made. The caller captures the roster
    and these descriptors under the same project lock.
    """
    descriptor = _descriptor_from_entry(entry)
    if "url" in descriptor:
        with project_read_lock(path):
            imported = _imported_payload(path, descriptor["url"])
        descriptor["import_sha256"] = (
            hashlib.sha256(imported[0][0]).hexdigest() if imported is not None else None
        )
    return descriptor


def source_version_key(descriptor: dict) -> str:
    """Stable descriptor identity, not the digest of acquired source content."""
    canonical = _descriptor_from_entry(descriptor)
    if canonical != descriptor:
        raise ValueError("invalid_source_identity")
    encoded = json.dumps(
        canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verify_legacy_link_snapshot(path: str, session_id: str, compiled: dict) -> str:
    """Verify trusted legacy extract against its original frozen link bytes.

    Return "verified" or "missing" (no raw verification is possible).
    A claimed wrong path, partial pair, invalid metadata, digest mismatch
    or storage error raises a typed integrity error. Never retrieve,
    extract, publish or manufacture a version receipt.
    """
    try:
        descriptor = _descriptor_from_entry(compiled)
        if (
            "url" not in descriptor
            or compiled.get("source_version_key") is not None
            or not isinstance(session_id, str)
            or not re.fullmatch(r"[0-9a-f-]{36}", session_id)
        ):
            raise ValueError("invalid_source_identity")
        source_id = descriptor["id"].split(":", 1)[1]
        expected = f"artifacts/source_material/snapshots/{session_id}/{source_id}"
        claimed = compiled.get("snapshot_path")
        if claimed is not None and claimed != expected:
            raise ValueError("invalid_source_snapshot")
        with project_write_lock(path, advance_revision=False):
            frozen = _read_frozen_link(path, expected, descriptor["url"])
        if frozen is None:
            return "missing"
        raw, media, resolved = frozen[0]
        excerpt = compiled.get("excerpt")
        if (
            compiled.get("status") != "retrieved"
            or compiled.get("incomplete_extract")
            or not isinstance(excerpt, str)
            or not excerpt.strip()
            or hashlib.sha256(excerpt.encode("utf-8")).hexdigest() != compiled.get("excerpt_sha256")
            or hashlib.sha256(raw).hexdigest() != compiled.get("content_sha256")
            or media != compiled.get("content_type")
            or resolved != compiled.get("resolved_url")
        ):
            raise ValueError("invalid_source_snapshot")
        return "verified"
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        project_evidence.ProjectError,
    ) as exc:
        raise ValueError("source_snapshot_integrity_failed") from exc


def _version_snapshot(session_id: str, descriptor: dict, version_key: str) -> str:
    if (
        not isinstance(session_id, str)
        or not re.fullmatch(r"[0-9a-f-]{36}", session_id)
        or source_version_key(descriptor) != version_key
    ):
        raise ValueError("source_version_identity_mismatch")
    source_id = descriptor["id"].split(":", 1)[1]
    return (
        f"artifacts/source_material/snapshots/{session_id}/{source_id}/versions/{version_key}"
        "/source"
    )


def _publish_version_pair(
    path: str, snapshot: str, raw: bytes, receipt: bytes, is_pdf: bool
) -> None:
    """Publish a complete new version; never overwrite an existing directory.

    Caller holds the project lock and has checked the canonical receipt.
    Bundle storage already has a grouped atomic member transaction. A directory
    project instead stages both files in a private same-filesystem directory
    outside the exportable project, then atomically renames that directory.
    An interruption before rename leaves no canonical partial version.
    """
    raw_member = snapshot + (".pdf" if is_pdf else ".bin")
    receipt_member = snapshot + ".json"
    target = project_path(path)
    if target.suffix == ".json":
        project_evidence._write(path, {raw_member: raw, receipt_member: receipt})
        return
    destination = (target / snapshot).parent
    ancestor = destination
    while ancestor != target:
        if ancestor.is_symlink():
            raise ValueError("source_snapshot_integrity_failed")
        ancestor = ancestor.parent
    if os.path.lexists(destination):
        raise ValueError("source_snapshot_integrity_failed")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".sigma-source-", dir=target.parent) as temporary:
        from pathlib import Path

        staged = Path(temporary)
        for member, payload in ((raw_member, raw), (receipt_member, receipt)):
            with (staged / member.rsplit("/", 1)[1]).open("xb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
        fd = os.open(staged, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        # Same-filesystem rename is the publication boundary. EXDEV or
        # permission failure is explicit; there is no nonatomic fallback.
        if os.path.lexists(destination):
            raise ValueError("source_snapshot_integrity_failed")
        os.rename(staged, destination)
        fd = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _version_ready(row: dict) -> bool:
    excerpt = row.get("excerpt")
    quality = row.get("extraction_quality")
    return (
        row.get("status") == "retrieved"
        and row.get("retrieval_status") == "retrieved"
        and row.get("incomplete_extract") is False
        and isinstance(quality, dict)
        and quality.get("state") == "adequate"
        and isinstance(excerpt, str)
        and bool(excerpt.strip())
        and len(excerpt) <= MAX_EXTRACT
        and hashlib.sha256(excerpt.encode("utf-8")).hexdigest() == row.get("excerpt_sha256")
    )


def _version_receipt(path: str, snapshot: str, descriptor: dict, version_key: str) -> dict | None:
    """Read one immutable raw/receipt pair under the caller's project lock."""
    is_pdf = "sha256" in descriptor
    raw_member = snapshot + (".pdf" if is_pdf else ".bin")
    try:
        raw = project_evidence._read(path, raw_member)
        receipt = project_evidence._read(path, snapshot + ".json")
        if raw is None and receipt is None:
            target = project_path(path)
            if target.suffix != ".json" and os.path.lexists((target / snapshot).parent):
                raise ValueError("invalid_source_snapshot")
            return None
        if raw is None or receipt is None or len(raw) > MAX_REMOTE_BYTES:
            raise ValueError("incomplete_source_snapshot")
        saved = json.loads(receipt)
        # The receipt is path-independent so independent project/session
        # copies can retain its original bytes without rewriting evidence.
        row = {
            **saved["compiled"],
            "snapshot_path": raw_member if is_pdf else snapshot,
        }
        digest = hashlib.sha256(raw).hexdigest()
        if (
            saved["descriptor"] != descriptor
            or saved["version_key"] != version_key
            or saved["content_sha256"] != digest
            or row.get("content_sha256") != digest
            or row.get("source_version_key") != version_key
            or _descriptor_from_entry(row) != descriptor
            or "snapshot_path" in saved["compiled"]
            or not _version_ready(row)
            or (is_pdf and (digest != descriptor["sha256"] or not raw.startswith(b"%PDF-")))
            or (
                not is_pdf
                and (
                    descriptor["import_sha256"] not in {None, digest}
                    or row.get("content_type") not in _SUPPORTED_MEDIA_TYPES
                    or not isinstance(row.get("resolved_url"), str)
                    or not row["resolved_url"]
                )
            )
        ):
            raise ValueError("invalid_source_snapshot")
        return row
    except (
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OSError,
        project_evidence.ProjectError,
    ) as exc:
        raise ValueError("source_snapshot_integrity_failed") from exc


def verify_compiled_source(path: str, session_id: str, descriptor: dict, compiled: dict) -> bool:
    """Verify a versioned ready extract against its immutable raw receipt.

    This does not claim fresh extraction or network access. A missing or
    damaged modern receipt fails closed; legacy extract-only policy is separate.
    """
    try:
        key = source_version_key(descriptor)
        snapshot = _version_snapshot(session_id, descriptor, key)
        with project_write_lock(path, advance_revision=False):
            saved = _version_receipt(path, snapshot, descriptor, key)
        return saved is not None and saved == compiled
    except (ValueError, OSError, project_evidence.ProjectError):
        return False


def _compile_versioned_entry(
    path: str,
    entry: dict,
    session_id: str,
    version_key: str,
    *,
    alternative_transport: Callable[[str], tuple[bytes, str, str]] | None,
    port: EvidenceIOPort | None,
) -> dict:
    """Use native retrieval/extraction, with an immutable per-version receipt."""
    try:
        descriptor = _descriptor_from_entry(entry)
        snapshot = _version_snapshot(session_id, descriptor, version_key)
        is_pdf = "sha256" in descriptor
        raw: bytes | None = None
        with project_write_lock(path, advance_revision=False):
            saved = _version_receipt(path, snapshot, descriptor, version_key)
            if saved is not None:
                return saved
            if is_pdf:
                try:
                    metadata, raw = project_evidence.get_pdf(path, entry["id"].split(":", 1)[1])
                except (OSError, ValueError, project_evidence.ProjectError) as exc:
                    raise ValueError("source_descriptor_changed") from exc
                if (
                    metadata["sha256"] != descriptor["sha256"]
                    or hashlib.sha256(raw).hexdigest() != descriptor["sha256"]
                ):
                    raise ValueError("source_descriptor_changed")
                imported = None
            else:
                try:
                    imported = _imported_payload(path, descriptor["url"])
                except (OSError, ValueError, project_evidence.ProjectError) as exc:
                    raise ValueError("imported_source_integrity_failed") from exc
                observed = hashlib.sha256(imported[0][0]).hexdigest() if imported else None
                if observed != descriptor["import_sha256"]:
                    raise ValueError("source_descriptor_changed")
        if is_pdf:
            if raw is None:
                raise ValueError("source_snapshot_integrity_failed")
            pages, text, truncated = project_evidence._extract(raw)
            if not text.strip():
                raise ValueError("no_extractable_text")
            result = {
                "status": "retrieved",
                "retrieval_status": "retrieved",
                "content_sha256": descriptor["sha256"],
                "extraction_quality": research_source_quality.assess_extraction(
                    text, incomplete=truncated
                ),
                "pages": pages,
                "excerpt": text,
                "excerpt_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "incomplete_extract": truncated,
                "reason": None,
                "provenance": "User-supplied document; claims are unverified source assertions.",
            }
        else:
            if imported is None:
                fetched, import_metadata = _fetch_supplied_entry(path, descriptor)
            else:
                fetched, import_metadata = imported
            raw = fetched[0]
            result = read_link(descriptor["url"], fetched)
            if result["status"] == "retrieved" and import_metadata:
                acquisition = _source_import_metadata(
                    import_metadata, import_metadata.get("retrieved_at")
                )
                if acquisition.get("retrieved_at") is None:
                    acquisition.pop("retrieved_at", None)
                result.update(acquisition)
            if port is not None and result.get("extraction_quality", {}).get("reason") in {
                "navigation_or_index_only",
                "headings_only",
            }:
                alternatives = _discover_supplied_alternatives(
                    path, session_id, entry, fetched, alternative_transport, port=port
                )
                if alternatives is not None:
                    result["approved_alternative_discovery"] = alternatives
            result["provenance"] = (
                "User-supplied external document; extracted assertions are unverified."
            )
        row = {
            **entry,
            **descriptor,
            **result,
            "source_version_key": version_key,
            "snapshot_path": snapshot + ".pdf" if is_pdf else snapshot,
        }
        if not _version_ready(row):
            # Failed or partial extraction is advisory, never a frozen usable
            # extract; explicit Resume may retry under existing transport caps.
            reason = row.get("reason") or row.get("extraction_quality", {}).get("reason")
            return {
                **row,
                "status": "unavailable",
                "reason": reason or "incomplete_extract",
                "excerpt": "",
                "excerpt_sha256": None,
                "incomplete_extract": True,
                "snapshot_path": None,
            }
        with project_write_lock(path):
            saved = _version_receipt(path, snapshot, descriptor, version_key)
            if saved is not None:
                return saved
            if raw is None:
                raise ValueError("source_snapshot_integrity_failed")
            digest = hashlib.sha256(raw).hexdigest()
            if row["content_sha256"] != digest:
                raise ValueError("source_snapshot_integrity_failed")
            receipt = json.dumps(
                {
                    "descriptor": descriptor,
                    "version_key": version_key,
                    "content_sha256": digest,
                    "compiled": {
                        key: value for key, value in row.items() if key != "snapshot_path"
                    },
                },
                ensure_ascii=False,
                sort_keys=True,
            ).encode("utf-8")
            try:
                _publish_version_pair(path, snapshot, raw, receipt, is_pdf)
            except (OSError, ValueError, project_evidence.ProjectError) as exc:
                # Publication failure is a storage/integrity blocker, not
                # an ordinary inaccessible-document advisory.
                raise ValueError("source_snapshot_integrity_failed") from exc
        return row
    except (ValueError, OSError, http.client.HTTPException, project_evidence.ProjectError) as exc:
        return {
            **_frozen_link_failure(entry, exc),
            "source_version_key": version_key,
            "content_sha256": None,
            "excerpt_sha256": None,
            "incomplete_extract": True,
            "snapshot_path": None,
        }


def compile_entry(
    path: str,
    entry: dict,
    session_id: str | None = None,
    *,
    version_key: str | None = None,
    alternative_transport: Callable[[str], tuple[bytes, str, str]] | None = None,
    port: EvidenceIOPort | None = None,
) -> dict:
    """Convert a frozen source entry into a content-bearing evidence record."""
    # Acquisition receipts are assigned by the transport, never by source input.
    entry = {
        key: value
        for key, value in entry.items()
        if key not in {"acquisition_intent", "robots_policy"}
    }
    if version_key is not None:
        if session_id is None:
            return _frozen_link_failure(entry, ValueError("source_version_identity_mismatch"))
        return _compile_versioned_entry(
            path,
            entry,
            session_id,
            version_key,
            alternative_transport=alternative_transport,
            port=port,
        )
    if entry["id"].startswith("uploaded-pdf:"):
        try:
            identifier = entry["id"].split(":", 1)[1]
            metadata, pdf = project_evidence.get_pdf(path, identifier)
            if metadata["sha256"] != entry["sha256"]:
                raise ValueError("attachment_changed_after_session_start")
            pages, text, truncated = project_evidence._extract(pdf)
            if not text.strip():
                raise ValueError("no_extractable_text")
            snapshot_path = None
            if session_id is not None:
                if not re.fullmatch(r"[0-9a-f-]{36}", session_id) or not re.fullmatch(
                    r"[0-9a-f]{32}", identifier
                ):
                    raise ValueError("invalid_source_identity")
                snapshot_path = f"artifacts/source_material/snapshots/{session_id}/{identifier}.pdf"
                with project_write_lock(path):
                    saved = project_evidence._read(path, snapshot_path)
                    if saved is None:
                        project_evidence._write(path, {snapshot_path: pdf})
                    elif hashlib.sha256(saved).hexdigest() != entry["sha256"]:
                        raise ValueError("attachment_snapshot_changed")
            return {
                **entry,
                "status": "retrieved",
                "retrieval_status": "retrieved",
                "content_sha256": entry["sha256"],
                "extraction_quality": research_source_quality.assess_extraction(
                    text, incomplete=truncated
                ),
                "pages": pages,
                "excerpt": text,
                "excerpt_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
                "incomplete_extract": truncated,
                "snapshot_path": snapshot_path,
                "reason": None,
            }
        except (ValueError, OSError, project_evidence.ProjectError) as exc:
            return {**entry, "status": "unavailable", "reason": str(exc)[:160], "excerpt": ""}
    if entry["id"].startswith("uploaded-link:"):
        fetched = None
        import_metadata: dict = {}
        snapshot = None
        new_fetch = False
        if session_id is not None:
            source_id = entry["id"].split(":", 1)[1]
            if not re.fullmatch(r"[0-9a-f-]{36}", session_id) or not re.fullmatch(
                r"[0-9a-f]{32}", source_id
            ):
                return {**entry, "status": "unavailable", "reason": "invalid_source_identity"}
            snapshot = f"artifacts/source_material/snapshots/{session_id}/{source_id}"
            try:
                with project_write_lock(path, advance_revision=False):
                    frozen = _read_frozen_link(path, snapshot, entry["url"])
                if frozen is not None:
                    fetched, import_metadata = frozen
            except (ValueError, OSError, project_evidence.ProjectError) as exc:
                return _frozen_link_failure(entry, exc)
            if fetched is None:
                try:
                    imported = _imported_payload(path, entry["url"])
                    if imported is None:
                        fetched, import_metadata = _fetch_supplied_entry(path, entry)
                    else:
                        fetched, import_metadata = imported
                    new_fetch = True
                except (
                    ValueError,
                    OSError,
                    TimeoutError,
                    ssl.SSLError,
                    http.client.HTTPException,
                ) as exc:
                    return {
                        **entry,
                        "status": "unavailable",
                        "retrieval_status": "unavailable",
                        "extraction_quality": research_source_quality.assess_extraction(None),
                        "reason": str(exc)[:160] or type(exc).__name__,
                    }
        if session_id is None:
            try:
                imported = _imported_payload(path, entry["url"])
                if imported is not None:
                    fetched, import_metadata = imported
                else:
                    fetched, import_metadata = _fetch_supplied_entry(path, entry)
            except (ValueError, OSError, http.client.HTTPException) as exc:
                return {
                    **entry,
                    "status": "unavailable",
                    "retrieval_status": "unavailable",
                    "extraction_quality": research_source_quality.assess_extraction(None),
                    "reason": str(exc)[:160] or type(exc).__name__,
                }
        if import_metadata:
            import_metadata = _source_import_metadata(
                import_metadata, import_metadata.get("retrieved_at")
            )
            if import_metadata.get("retrieved_at") is None:
                import_metadata.pop("retrieved_at", None)
        result = read_link(entry["url"], fetched)
        if result["status"] == "retrieved" and import_metadata:
            result.update(import_metadata)
        if new_fetch and snapshot is not None:
            assert fetched is not None
            binary, content_type, resolved = fetched
            try:
                with project_write_lock(path):
                    # First committed snapshot wins. Do not publish or dispatch
                    # different bytes if another compiler committed during I/O.
                    frozen = _read_frozen_link(path, snapshot, entry["url"])
                    if frozen is None and result["status"] == "retrieved":
                        project_evidence._write(
                            path,
                            {
                                snapshot + ".bin": binary,
                                snapshot + ".json": json.dumps(
                                    {
                                        "url": entry["url"],
                                        "resolved_url": resolved,
                                        "content_type": content_type,
                                        "sha256": hashlib.sha256(binary).hexdigest(),
                                        "import_metadata": import_metadata,
                                        "retrieved_at": result["retrieved_at"],
                                    },
                                    sort_keys=True,
                                ).encode(),
                            },
                        )
                if frozen is not None:
                    fetched, import_metadata = frozen
                    result = read_link(entry["url"], fetched)
                    if result["status"] == "retrieved":
                        result.update(import_metadata)
            except (ValueError, OSError, project_evidence.ProjectError) as exc:
                return _frozen_link_failure(entry, exc)
        if (
            session_id is not None
            and port is not None
            and fetched is not None
            and result.get("extraction_quality", {}).get("reason")
            in {"navigation_or_index_only", "headings_only"}
        ):
            # Explicit server authority permits discovery, not a replacement of
            # the user-supplied mandatory premise or a silent completeness claim.
            alternatives = _discover_supplied_alternatives(
                path, session_id, entry, fetched, alternative_transport, port=port
            )
            if alternatives is not None:
                result["approved_alternative_discovery"] = alternatives
        return {
            **entry,
            **result,
            "snapshot_path": snapshot,
            "provenance": "User-supplied external document; extracted assertions are unverified.",
        }
    return {**entry, "status": "unavailable", "reason": "unsupported_source_type"}


MAX_OPTIONAL_ATTEMPTS = 4
MAX_OPTIONAL_BYTES = 2 * 1024 * 1024


def _approved_external_url(url: str, approved_urls: frozenset[str]) -> bool:
    """Exact trusted operator allowlist, never a model-supplied authority."""
    if url not in approved_urls or len(url) > 2048 or any(ord(c) < 32 for c in url):
        return False
    try:
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or parts.port not in {None, 443}
            or parts.hostname.lower().rstrip(".") == "localhost"
        ):
            return False
        try:
            return ipaddress.ip_address(parts.hostname).is_global
        except ValueError:
            return True  # Live transport still performs pinned public DNS validation.
    except ValueError:
        return False


def acquire_external_evidence(
    path: str,
    session_id: str,
    url: str,
    *,
    port: EvidenceIOPort,
    query: str,
    approved_urls: frozenset[str],
    attempt_limit: int,
    transport: Callable[[str], tuple[bytes, str, str]] | None = None,
    allow_live: bool = False,
    retry_failed: bool = False,
    retry_condition: str | None = None,
    authority_check: Callable[[], bool] | None = None,
    initial_fetched: tuple[bytes, str, str] | None = None,
) -> dict:
    """Acquire optional evidence with explicit scope, durable bounded attempts.

    Trusted application code supplies approved_urls, the cap and live authority;
    neither a model nor an imported session can grant them. The injected
    transport is for offline tests. Pending reservations never auto-replay.
    Only one hop from an inadequate index; alternate eligible links use the\n    same durable attempt cap. A supplied seed is the original fetched bytes.
    """
    if retry_condition is not None and (
        not isinstance(retry_condition, str)
        or re.fullmatch(r"[0-9a-f]{64}", retry_condition) is None
        or authority_check is None
    ):
        return {"status": "denied", "reason": "invalid_retry_condition", "sources": []}
    if not _approved_external_url(url, approved_urls):
        return {"status": "denied", "reason": "unapproved_external_destination", "sources": []}
    if transport is None and (
        not allow_live or authority_check is None or _OFFLINE_ACQUISITION.get()
    ):
        return {"status": "denied", "reason": "live_acquisition_not_authorized", "sources": []}
    if authority_check is not None and not authority_check():
        return {"status": "denied", "reason": "external_authority_revoked", "sources": []}
    if type(attempt_limit) is not int or not 1 <= attempt_limit <= MAX_OPTIONAL_ATTEMPTS:
        return {"status": "denied", "reason": "invalid_acquisition_budget", "sources": []}
    try:
        if str(UUID(session_id)) != session_id:
            raise ValueError("noncanonical_session_id")
    except (ValueError, TypeError):
        return {"status": "denied", "reason": "invalid_session_id", "sources": []}
    # Validate actual membership before consulting or writing a ledger.
    try:
        project_evidence._require_source_editor()
        port.read(path, session_id)
    except project_evidence.ProjectError:
        return {"status": "denied", "reason": "source_access_not_authorized", "sources": []}
    prefix = f"artifacts/source_material/snapshots/{session_id}/optional"
    ledger_path = prefix + "/acquisition.json"

    def read_ledger() -> dict:
        raw = project_evidence._read(path, ledger_path)
        if raw is None:
            return {"version": 1, "attempt_limit": attempt_limit, "attempts": []}
        ledger = json.loads(raw)
        if (
            not isinstance(ledger, dict)
            or ledger.get("version") != 1
            or type(ledger.get("attempt_limit")) is not int
            or not 1 <= ledger["attempt_limit"] <= MAX_OPTIONAL_ATTEMPTS
            or not isinstance(ledger.get("attempts"), list)
            or len(ledger["attempts"]) > ledger["attempt_limit"]
            or any(
                not isinstance(row, dict)
                or row.get("number") != index
                or not isinstance(row.get("url"), str)
                or row.get("status") not in {"pending", "finished"}
                for index, row in enumerate(ledger["attempts"], 1)
            )
        ):
            raise ValueError("invalid_optional_acquisition_ledger")
        return ledger

    def encoded(ledger: dict) -> bytes:
        return json.dumps(ledger, ensure_ascii=False, sort_keys=True).encode("utf-8")

    def acquire(target: str, parent: str | None) -> tuple[dict, bytes | None]:
        if authority_check is not None and not authority_check():
            return {"status": "denied", "reason": "external_authority_revoked"}, None
        if not _approved_external_url(target, approved_urls):
            return {"status": "denied", "reason": "unapproved_external_destination"}, None
        with project_write_lock(path):
            ledger = read_ledger()
            rows = [row for row in ledger["attempts"] if row["url"] == target]
            if rows:
                previous = rows[-1]
                if previous["status"] == "pending":
                    return {"status": "pending", "reason": "interrupted_or_in_progress"}, None
                saved = previous.get("source")
                if not isinstance(saved, dict):
                    raise ValueError("invalid_optional_source_checkpoint")
                saved_payload = None
                member = saved.get("snapshot_path")
                if member is not None:
                    expected_member = f"{prefix}/{previous['number']}.bin"
                    if member != expected_member:
                        raise ValueError("invalid_optional_snapshot_path")
                    saved_payload = project_evidence._read(path, expected_member)
                    if (
                        saved_payload is None
                        or len(saved_payload) > MAX_OPTIONAL_BYTES
                        or hashlib.sha256(saved_payload).hexdigest() != saved.get("content_sha256")
                        or not _approved_external_url(saved.get("resolved_url", ""), approved_urls)
                    ):
                        raise ValueError("optional_source_snapshot_integrity_failed")
                if saved.get("status") == "retrieved":
                    excerpt = saved.get("excerpt")
                    if (
                        saved_payload is None
                        or not isinstance(excerpt, str)
                        or hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
                        != saved.get("excerpt_sha256")
                    ):
                        raise ValueError("optional_source_extract_integrity_failed")
                    return saved, saved_payload
                # Only a new trusted condition can reopen a permanent failure.
                # Old ledgers without a condition remain conservatively fenced.
                # A changed request ID alone is not a changed prerequisite.
                previous_condition = previous.get("retry_condition")
                changed_condition = (
                    retry_condition is not None
                    and isinstance(previous_condition, str)
                    and re.fullmatch(r"[0-9a-f]{64}", previous_condition) is not None
                    and previous_condition != retry_condition
                    and not any(row.get("retry_condition") == retry_condition for row in rows)
                )
                if not changed_condition and not (
                    retry_failed and saved.get("retryable_failure") is True
                ):
                    return saved, saved_payload
            cap = min(ledger["attempt_limit"], attempt_limit)
            if len(ledger["attempts"]) >= cap:
                return {"status": "exhausted", "reason": "acquisition_budget_exhausted"}, None
            number = len(ledger["attempts"]) + 1
            retry_delay = _RETRY_DELAYS_SECONDS[min(len(rows) - 1, 1)] if rows else 0.0
            ledger["attempts"].append(
                {
                    "number": number,
                    "url": target,
                    "parent_url": parent,
                    "status": "pending",
                    **({"retry_condition": retry_condition} if retry_condition is not None else {}),
                }
            )
            project_evidence._write(path, {ledger_path: encoded(ledger)})
        payload = None
        retryable = False
        try:
            if retry_delay:
                time.sleep(retry_delay)
            if authority_check is not None and not authority_check():
                raise ValueError("external_authority_revoked")
            fetched = (
                initial_fetched
                if parent is None and target == url and initial_fetched is not None
                else transport(target)
                if transport is not None
                else _fetch_url_once(
                    target,
                    approved_urls=approved_urls,
                    max_bytes=MAX_OPTIONAL_BYTES,
                    authority_check=authority_check,
                )
            )
            data, media_type, resolved = fetched
            if (
                len(data) > MAX_OPTIONAL_BYTES
                or media_type not in _SUPPORTED_MEDIA_TYPES
                or not _approved_external_url(resolved, approved_urls)
            ):
                raise ValueError("optional_source_outside_policy")
            payload = data
            result = read_link(target, fetched)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            retryable = _transient_failure(exc)
            result = {
                "status": "unavailable",
                "url": target,
                "retrieval_status": "unavailable",
                "extraction_quality": research_source_quality.assess_extraction(None),
                "reason": str(exc)[:160],
            }
        result["retryable_failure"] = retryable
        result["id"] = "external:" + hashlib.sha256(target.encode("utf-8")).hexdigest()
        result["acquisition_attempt_number"] = number
        result["acquisition_parent_url"] = parent
        result["publication_date"] = None
        result["provenance"] = "Optional external source; assertions are unverified evidence."
        with project_write_lock(path):
            ledger = read_ledger()
            row = ledger["attempts"][number - 1]
            if row["url"] != target or row["status"] != "pending":
                raise ValueError("optional_acquisition_checkpoint_changed")
            updates = {}
            if payload is not None:
                member = f"{prefix}/{number}.bin"
                updates[member] = payload
                result["snapshot_path"] = member
            row.update(status="finished", source=result)
            updates[ledger_path] = encoded(ledger)
            project_evidence._write(path, updates)
        return result, payload

    try:
        first, payload = acquire(url, None)
    except (OSError, ValueError, project_evidence.ProjectError) as exc:
        return {"status": "unavailable", "reason": str(exc)[:160], "sources": []}
    results = [first]
    if (
        payload is not None
        and first.get("content_type") == "text/html"
        and first.get("extraction_quality", {}).get("reason")
        in {"navigation_or_index_only", "headings_only"}
    ):
        try:
            candidates = research_source_quality.relevant_links(
                payload.decode("utf-8"), first.get("resolved_url", url), query, approved_urls
            )
        except (UnicodeError, ValueError):
            candidates = []
        for candidate in candidates:
            if candidate == url:
                continue
            try:
                linked, _ = acquire(candidate, url)
            except (OSError, ValueError, project_evidence.ProjectError) as exc:
                linked = {"status": "unavailable", "reason": str(exc)[:160]}
            results.append(linked)
            if linked.get("status") in {"retrieved", "exhausted", "pending"}:
                break
            if linked.get("reason") == "external_authority_revoked":
                break
    return {
        "status": "available"
        if any(row.get("status") == "retrieved" for row in results)
        else first["status"],
        "sources": results,
        "reason": (
            first.get("reason")
            if not any(row.get("status") == "retrieved" for row in results)
            else None
        ),
    }


_OPTIONAL_AUTHORITY_ENV = "SIGMA_OPTIONAL_EVIDENCE_AUTHORITY"
_OFFLINE_ACQUISITION: ContextVar[bool] = ContextVar("offline_optional_acquisition", default=False)
_TEST_TRANSPORT: ContextVar[Callable[[str], tuple[bytes, str, str]] | None] = ContextVar(
    "offline_optional_test_transport", default=None
)


@contextmanager
def optional_acquisition_offline() -> Iterator[None]:
    """Replay harnesses prohibit live acquisition even under a configured policy."""
    token = _OFFLINE_ACQUISITION.set(True)
    try:
        yield
    finally:
        _OFFLINE_ACQUISITION.reset(token)


@contextmanager
def optional_acquisition_test_transport(
    transport: Callable[[str], tuple[bytes, str, str]],
) -> Iterator[None]:
    """Inject deterministic bytes for an explicitly offline scheduler test only.

    A saved request or environment setting cannot install this callable. It
    never enables the live transport and does not bypass authority or budgets.
    """
    if not _OFFLINE_ACQUISITION.get() or not callable(transport):
        raise ValueError("offline_test_transport_requires_offline_scope")
    token = _TEST_TRANSPORT.set(transport)
    try:
        yield
    finally:
        _TEST_TRANSPORT.reset(token)


def _optional_authority(
    path: str, session_id: str, record: dict[str, Any]
) -> tuple[frozenset[str], int] | None:
    """Server-operator scope only; never obtain permission from a saved project.

    A missing or malformed setting fails closed. Scope binds one exact project
    and session, at most sixteen HTTPS destinations and four durable attempts.
    No environment setting is written or enabled by this code.
    """
    raw = os.environ.get(_OPTIONAL_AUTHORITY_ENV, "")
    if not raw or len(raw) > 8192:
        return None
    if _OFFLINE_ACQUISITION.get() and _TEST_TRANSPORT.get() is None:
        return None

    def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_authority_field")
            result[key] = value
        return result

    try:
        policy = json.loads(raw, object_pairs_hook=unique_fields)
    except (ValueError, TypeError):
        return None
    if (
        not isinstance(policy, dict)
        or set(policy)
        != {
            "project_id",
            "session_id",
            "project_path",
            "approved_urls",
            "attempt_limit",
            "allow_live",
        }
        or policy.get("allow_live") is not True
        or not isinstance(record.get("project_id"), str)
        or not isinstance(record.get("id"), str)
        or policy["project_id"] != record["project_id"]
        or policy["session_id"] != session_id
        or record["id"] != session_id
        or not isinstance(policy["project_path"], str)
        or type(policy["attempt_limit"]) is not int
        or not 1 <= policy["attempt_limit"] <= MAX_OPTIONAL_ATTEMPTS
        or not isinstance(policy["approved_urls"], list)
        or not 1 <= len(policy["approved_urls"]) <= 16
        or any(not isinstance(url, str) for url in policy["approved_urls"])
    ):
        return None
    try:
        actual = inspect_project(path)
        canonical = str(project_path(path))
        if (
            canonical != policy["project_path"]
            or canonical != record.get("project_path")
            or actual.project.id != policy["project_id"]
        ):
            return None
    except (OSError, ValueError, project_evidence.ProjectError):
        return None
    approved = frozenset(policy["approved_urls"])
    if not all(_approved_external_url(url, approved) for url in approved):
        return None
    return approved, policy["attempt_limit"]


def _optional_role_slot(
    record: dict[str, Any], strategy_id: str, role: str, cycle: int
) -> dict[str, Any] | None:
    """Return only the currently eligible accepted role request origin."""
    if record.get("research_context_version") != 3 or record.get("status") not in {
        "queued",
        "running",
    }:
        return None
    branch = next(
        (
            row
            for row in record.get("strategy_runs", [])
            if isinstance(row, dict) and row.get("strategy_id") == strategy_id
        ),
        None,
    )
    if branch is None or branch.get("status") not in {"queued", "running"}:
        return None
    if any(
        isinstance(row, dict)
        and row.get("strategy_id") == strategy_id
        and (
            row.get("status") == "running"
            or (
                row.get("role") == role
                and row.get("cycle") == cycle
                and row.get("status") == "completed"
            )
        )
        for row in record.get("steps", [])
    ):
        return None
    prior_cycle = branch.get("cycle", 0)
    if role == "skeptic":
        if (
            cycle != prior_cycle
            or branch.get("pending_investigation") is None
            or branch.get("pending_skeptic") is not None
        ):
            return None
    elif role == "investigator":
        if (
            record.get("turn_limit_stop_requested")
            or cycle > record.get("cycle_limit", 0)
            or cycle not in {prior_cycle, prior_cycle + 1}
            or branch.get("pending_investigation") is not None
            or branch.get("pending_skeptic") is not None
        ):
            return None
    else:
        return None
    return {
        **record,
        "strategy_id": strategy_id,
        "artifacts": [
            row
            for row in record.get("artifacts", [])
            if isinstance(row, dict) and row.get("strategy_id") == strategy_id
        ],
        "pending_investigation": branch.get("pending_investigation"),
        "current_question": branch.get("current_question"),
    }


def _discover_supplied_alternatives(
    path: str,
    session_id: str,
    entry: dict,
    fetched: tuple[bytes, str, str],
    transport: Callable[[str], tuple[bytes, str, str]] | None,
    *,
    port: EvidenceIOPort,
) -> dict | None:
    def current_authority() -> tuple[frozenset[str], int] | None:
        try:
            record = port.read(path, session_id)
            stage = record.get("supplied_evidence_compilation")
            if (
                record.get("status") not in {"queued", "running"}
                or not isinstance(stage, dict)
                or stage.get("status") != "running"
                or entry not in record.get("uploaded_project_evidence", [])
                or any(row.get("id") == entry["id"] for row in stage.get("sources", []))
            ):
                return None
            return port.current_authority(path, session_id, record)
        except (OSError, ValueError, project_evidence.ProjectError):
            return None

    authority = current_authority()
    if authority is None or entry["url"] not in authority[0]:
        return None
    approved, cap = authority
    record = port.read(path, session_id)
    discovered = acquire_external_evidence(
        path,
        session_id,
        entry["url"],
        port=port,
        query=str(record.get("problem") or "")[:1000],
        approved_urls=approved,
        attempt_limit=cap,
        transport=transport,
        allow_live=transport is None,
        authority_check=lambda: current_authority() == authority,
        initial_fetched=fetched,
    )
    return {
        "status": discovered["status"],
        "premise_replacement": False,
        "sources": [
            {
                "id": row.get("id"),
                "url": row.get("url"),
                "status": row.get("status"),
                "content_sha256": row.get("content_sha256"),
                "snapshot_path": row.get("snapshot_path"),
            }
            for row in discovered["sources"]
        ],
    }


async def service_optional_role_evidence(
    path: str,
    session_id: str,
    strategy_id: str,
    role: str,
    cycle: int,
    state_lock: asyncio.Lock,
    *,
    port: EvidenceIOPort,
    transport: Callable[[str], tuple[bytes, str, str]] | None = None,
) -> None:
    """Bounded acquisition for accepted, immediately preceding role requests.

    Invoked before model preflight, outside the provider gate. Never hold the
    session state lock across transport. The durable acquisition ledger fences
    duplicate and interrupted attempts independently of a role request.
    """
    if transport is None and _OFFLINE_ACQUISITION.get():
        transport = _TEST_TRANSPORT.get()
    async with state_lock:
        record = port.read(path, session_id)
        authority = port.current_authority(path, session_id, record)
        branch_record = _optional_role_slot(record, strategy_id, role, cycle)
        if branch_record is None:
            return
        question = str(branch_record.get("current_question") or record.get("problem") or "")[:1000]
        project_id = record["project_id"]
    resolve_requests = port.resolve_requests
    if resolve_requests is None:
        return
    requests = resolve_requests(branch_record, role, cycle)

    def request_is_current(current: dict[str, Any], expected: dict[str, Any]) -> bool:
        slot = _optional_role_slot(current, strategy_id, role, cycle)
        return (
            current.get("project_id") == project_id
            and slot is not None
            and port.current_authority(path, session_id, current) == authority
            and expected in resolve_requests(slot, role, cycle)[:4]
        )

    for request in requests[:4]:
        target = request.get("target")
        request_id = request.get("request_id")
        if (
            request.get("kind") != "external_evidence"
            or not isinstance(target, str)
            or not isinstance(request_id, str)
            or not re.fullmatch(r"[0-9a-f]{64}", request_id)
        ):
            continue
        focused = research_source_quality.focused_source_target(target)
        if focused is None and not target.startswith(("https://", "http://")):
            continue
        url, acquisition_query = focused if focused is not None else (target, question)
        async with state_lock:
            current = port.read(path, session_id)
            if not request_is_current(current, request):
                return
            key = dependency_key(project_id, session_id, strategy_id, "external_evidence", target)
            slot = _optional_role_slot(current, strategy_id, role, cycle)
            if slot is None:
                return
            saved_lookup = research_source_quality.lookup_saved_passages(
                slot, query=target, limit=2, byte_limit=8000
            )
            lookup = lookup_facts(saved_lookup)
            condition = acquisition_condition(authority, lookup)
            decision, prior = acquisition_decision(
                acquisition_history(current.get("optional_external_evidence_requests", [])),
                key=key,
                condition=condition,
                request_id=request_id,
                legacy_conditions=legacy_acquisition_conditions(authority, lookup),
            )
        if saved_lookup["status"] == "available":
            decision = "reuse_verified_snapshot"
            result = {"status": "available", "reason": None, "sources": []}
        elif prior is not None and decision.startswith("suppress_"):
            result = {
                "status": prior.status,
                "reason": prior.reason,
                "sources": [],
            }
        elif authority is None:
            result = {
                "status": "unavailable",
                "reason": "trusted_authority_unavailable",
                "sources": [],
            }
        else:
            approved, attempt_limit = authority

            def still_authorized(expected: dict[str, Any] = request) -> bool:
                try:
                    latest = port.read(path, session_id)
                    return request_is_current(latest, expected)
                except (OSError, ValueError, project_evidence.ProjectError):
                    return False

            result = await asyncio.to_thread(
                acquire_external_evidence,
                path,
                session_id,
                url,
                port=port,
                query=acquisition_query,
                approved_urls=approved,
                attempt_limit=attempt_limit,
                transport=transport,
                allow_live=transport is None,
                authority_check=still_authorized,
                retry_failed=decision == "bounded_transient_retry",
                retry_condition=condition,
            )
        async with state_lock:
            current = port.read(path, session_id)
            if not request_is_current(current, request):
                # The durable transport ledger retains the reserved attempt;
                # a superseded slot must not publish newly eligible evidence.
                return
            sources = current.setdefault("optional_external_evidence", [])
            requests_log = current.setdefault("optional_external_evidence_requests", [])
            if not isinstance(sources, list) or not isinstance(requests_log, list):
                return
            for source in result.get("sources", []):
                if not isinstance(source, dict) or not isinstance(source.get("id"), str):
                    continue
                identity = (
                    source["id"],
                    source.get("content_sha256"),
                    source.get("excerpt_sha256"),
                )
                already_saved = any(
                    isinstance(saved, dict)
                    and (
                        saved.get("id"),
                        saved.get("content_sha256"),
                        saved.get("excerpt_sha256"),
                    )
                    == identity
                    for saved in sources
                )
                if not already_saved and len(sources) < MAX_OPTIONAL_ATTEMPTS:
                    sources.append(source)
            outcome = {
                "request_id": request_id,
                "strategy_id": strategy_id,
                "destination_role": role,
                "destination_cycle": cycle,
                "dependency_key": key,
                "acquisition_condition": condition,
                "acquisition_decision": decision,
                **({"target": target, "query": acquisition_query} if focused is not None else {}),
                "retryable": (
                    prior.retryable
                    if prior is not None and decision.startswith("suppress_")
                    else any(
                        source.get("retryable_failure") is True
                        for source in result.get("sources", [])
                        if isinstance(source, dict)
                    )
                ),
                "status": result.get("status", "unavailable"),
                "reason": result.get("reason"),
                "source_ids": [
                    source["id"]
                    for source in result.get("sources", [])
                    if isinstance(source, dict) and isinstance(source.get("id"), str)
                ],
            }
            if outcome not in requests_log:
                requests_log[:] = [
                    row
                    for row in requests_log
                    if not isinstance(row, dict) or row.get("request_id") != request_id
                ]
                requests_log.append(outcome)
                if len(requests_log) > 16:
                    del requests_log[:-16]
            # Acquisition results are advisory and never mutate role status or
            # mandatory premise checks. The durable ledger retains attempts
            # even when a stopped or superseded slot cannot publish evidence.
            port.save(path, current)
